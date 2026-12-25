"""REST endpoints consumed by the WPF desktop client (prefix ``/api/v1``)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select

from .. import APP_NAME, __version__
from ..context import AppContext, get_ctx
from ..errors import PayloadTooLargeError, UnprocessableError
from ..models import Dataset, Forecast, TrainedModel
from ..schemas import (
    DashboardSummary,
    DatabaseStatus,
    DatasetDetail,
    DatasetSummary,
    ForecastDetail,
    ForecastList,
    ForecastRequest,
    HealthResponse,
    LlmStatus,
    ModelSummary,
    MonthlySeries,
    NoteClassificationOut,
    NoteClassificationRequest,
    NoteClassificationResponse,
    ServerSettings,
    ServerSettingsUpdate,
    TrainRequest,
)
from ..services import dataset_service, forecast_service, forecasting, model_service
from ..services.settings_service import update_server_settings

router = APIRouter()

ALLOWED_EXTENSIONS = (".csv", ".txt", ".tsv", ".xlsx")
OLD_EXCEL_EXTENSIONS = (".xls", ".xlsb")


# ------------------------------------------------------------------ health


@router.get("/health", response_model=HealthResponse, tags=["system"])
def health(ctx: AppContext = Depends(get_ctx)) -> HealthResponse:
    connected, error = ctx.db.ping()
    llm = ctx.preprocessor.status()
    engine = "prophet" if forecasting.prophet_available() else "seasonal_trend"
    return HealthResponse(
        status="ok" if connected else "degraded",
        version=__version__,
        app_name=APP_NAME,
        database=DatabaseStatus(
            connected=connected,
            engine=ctx.db.display_name,
            version=ctx.db.server_version() if connected else None,
            error=None if connected else error,
        ),
        llm=LlmStatus(**llm),
        forecasting_engine=engine,
        prophet_version=forecasting.prophet_version(),
        server_time=datetime.now(timezone.utc),
    )


# ------------------------------------------------------------------ datasets


@router.post("/datasets", response_model=DatasetDetail, status_code=201, tags=["datasets"])
async def upload_dataset(
    file: UploadFile = File(..., description="Historical sales: a CSV, TSV or text file, or an Excel workbook (.xlsx)"),
    name: str | None = Form(default=None),
    column_mapping: str | None = Form(default=None, description='JSON object, e.g. {"date": "Day"}'),
    ctx: AppContext = Depends(get_ctx),
) -> DatasetDetail:
    filename = file.filename or "upload.csv"
    if filename.lower().endswith(OLD_EXCEL_EXTENSIONS):
        raise UnprocessableError(
            "This kind of Excel file cannot be read. Open it in Excel, save it as an Excel Workbook (.xlsx) or as CSV, "
            "and upload it again."
        )
    if not filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise UnprocessableError("Only .csv, .tsv, .txt or .xlsx (Excel workbook) files can be uploaded.")
    limit = ctx.settings.max_upload_bytes
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise PayloadTooLargeError(f"The file exceeds the {ctx.settings.max_upload_mb} MB upload limit.")
    overrides = None
    if column_mapping:
        try:
            overrides = json.loads(column_mapping)
        except json.JSONDecodeError as exc:
            raise UnprocessableError("column_mapping must be a JSON object.") from exc
        if not isinstance(overrides, dict) or not all(isinstance(v, str) for v in overrides.values()):
            raise UnprocessableError("column_mapping must map field names to column names.")

    def _ingest() -> DatasetDetail:
        with ctx.db.session() as session:
            server = ctx.server_settings(session)
            dataset = dataset_service.ingest_csv(
                session, data, filename, ctx.preprocessor_for(server.llm_enabled), name, overrides
            )
            session.commit()
            return dataset_service.dataset_detail(session, dataset.id)

    return await run_in_threadpool(_ingest)


@router.get("/datasets", response_model=list[DatasetSummary], tags=["datasets"])
def list_datasets(ctx: AppContext = Depends(get_ctx)) -> list[DatasetSummary]:
    with ctx.db.session() as session:
        return dataset_service.list_datasets(session)


@router.get("/datasets/{dataset_id}", response_model=DatasetDetail, tags=["datasets"])
def get_dataset(dataset_id: int, ctx: AppContext = Depends(get_ctx)) -> DatasetDetail:
    with ctx.db.session() as session:
        return dataset_service.dataset_detail(session, dataset_id)


@router.get("/datasets/{dataset_id}/monthly", response_model=MonthlySeries, tags=["datasets"])
def get_monthly(dataset_id: int, scope: str = "", ctx: AppContext = Depends(get_ctx)) -> MonthlySeries:
    with ctx.db.session() as session:
        return dataset_service.monthly_series(session, dataset_id, scope)


@router.delete("/datasets/{dataset_id}", status_code=204, tags=["datasets"])
def delete_dataset(dataset_id: int, ctx: AppContext = Depends(get_ctx)) -> Response:
    with ctx.db.session() as session:
        dataset_service.delete_dataset(session, dataset_id)
    return Response(status_code=204)


# ------------------------------------------------------------------ models


@router.post("/models/train", response_model=ModelSummary, status_code=201, tags=["models"])
def train_model(request: TrainRequest, ctx: AppContext = Depends(get_ctx)) -> ModelSummary:
    with ctx.db.session() as session:
        server = ctx.server_settings(session)
        model, warnings = model_service.train_model(
            session,
            request,
            llm_default=server.llm_enabled,
            interval_width=server.interval_width,
            min_months=ctx.settings.min_training_months,
        )
        session.commit()
        dataset = session.get(Dataset, model.dataset_id)
        return model_service.to_summary(model, dataset.name if dataset else None, warnings)


@router.get("/models", response_model=list[ModelSummary], tags=["models"])
def list_models(dataset_id: int | None = None, ctx: AppContext = Depends(get_ctx)) -> list[ModelSummary]:
    with ctx.db.session() as session:
        return model_service.list_models(session, dataset_id)


@router.get("/models/{model_id}", response_model=ModelSummary, tags=["models"])
def get_model(model_id: int, ctx: AppContext = Depends(get_ctx)) -> ModelSummary:
    with ctx.db.session() as session:
        model = model_service.get_model(session, model_id)
        dataset = session.get(Dataset, model.dataset_id)
        return model_service.to_summary(model, dataset.name if dataset else None)


@router.delete("/models/{model_id}", status_code=204, tags=["models"])
def delete_model(model_id: int, ctx: AppContext = Depends(get_ctx)) -> Response:
    with ctx.db.session() as session:
        model_service.delete_model(session, model_id)
    return Response(status_code=204)


# ------------------------------------------------------------------ forecasts


@router.post("/forecasts", response_model=ForecastDetail, status_code=201, tags=["forecasts"])
def create_forecast(request: ForecastRequest, ctx: AppContext = Depends(get_ctx)) -> ForecastDetail:
    with ctx.db.session() as session:
        server = ctx.server_settings(session)
        forecast = forecast_service.create_forecast(session, request)
        session.commit()
        return forecast_service.forecast_detail(session, forecast.id, server.history_months_in_chart)


@router.get("/forecasts", response_model=ForecastList, tags=["forecasts"])
def list_forecasts(
    dataset_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: AppContext = Depends(get_ctx),
) -> ForecastList:
    with ctx.db.session() as session:
        return forecast_service.list_forecasts(session, dataset_id, limit, offset)


@router.get("/forecasts/{forecast_id}", response_model=ForecastDetail, tags=["forecasts"])
def get_forecast(forecast_id: int, ctx: AppContext = Depends(get_ctx)) -> ForecastDetail:
    with ctx.db.session() as session:
        server = ctx.server_settings(session)
        return forecast_service.forecast_detail(session, forecast_id, server.history_months_in_chart)


@router.get("/forecasts/{forecast_id}/export.csv", tags=["forecasts"])
def export_forecast(forecast_id: int, ctx: AppContext = Depends(get_ctx)) -> Response:
    with ctx.db.session() as session:
        content = forecast_service.export_csv(session, forecast_id)
    return Response(
        content=content,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="forecast_{forecast_id}.csv"'},
    )


@router.delete("/forecasts/{forecast_id}", status_code=204, tags=["forecasts"])
def delete_forecast(forecast_id: int, ctx: AppContext = Depends(get_ctx)) -> Response:
    with ctx.db.session() as session:
        forecast_service.delete_forecast(session, forecast_id)
    return Response(status_code=204)


# ------------------------------------------------------------------ settings & dashboard


@router.get("/settings", response_model=ServerSettings, tags=["settings"])
def get_settings(ctx: AppContext = Depends(get_ctx)) -> ServerSettings:
    with ctx.db.session() as session:
        return ctx.server_settings(session)


@router.put("/settings", response_model=ServerSettings, tags=["settings"])
def put_settings(update: ServerSettingsUpdate, ctx: AppContext = Depends(get_ctx)) -> ServerSettings:
    with ctx.db.session() as session:
        result = update_server_settings(session, update, ctx.default_server_settings())
        session.commit()
        return result


@router.get("/dashboard/summary", response_model=DashboardSummary, tags=["system"])
def dashboard_summary(ctx: AppContext = Depends(get_ctx)) -> DashboardSummary:
    with ctx.db.session() as session:
        datasets = dataset_service.list_datasets(session)
        models = model_service.list_models(session)
        forecasts = forecast_service.list_forecasts(session, limit=1)
        return DashboardSummary(
            dataset_count=len(datasets),
            model_count=int(session.scalar(select(func.count(TrainedModel.id))) or 0),
            forecast_count=int(session.scalar(select(func.count(Forecast.id))) or 0),
            latest_dataset=datasets[0] if datasets else None,
            latest_model=models[0] if models else None,
            latest_forecast=forecasts.items[0] if forecasts.items else None,
        )


@router.post("/preprocessing/classify-notes", response_model=NoteClassificationResponse, tags=["preprocessing"])
def classify_notes(
    request: NoteClassificationRequest, ctx: AppContext = Depends(get_ctx)
) -> NoteClassificationResponse:
    with ctx.db.session() as session:
        server = ctx.server_settings(session)
    preprocessor = ctx.preprocessor_for(server.llm_enabled)
    results = preprocessor.classify_notes(request.notes)
    return NoteClassificationResponse(
        engine=preprocessor.engine_name,
        results=[
            NoteClassificationOut(
                note=n,
                label=results[n.strip()].label,
                confidence=results[n.strip()].confidence,
                source=results[n.strip()].source,
            )
            if n.strip() in results
            else NoteClassificationOut(note=n, label="other", confidence=0.0, source="none")
            for n in request.notes
        ],
    )
