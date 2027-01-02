-- The tables that version 1.0.0 of the service created on MySQL (SQLAlchemy create_all), kept unchanged so
-- the upgrade tests always start from a real 1.0.0 database. Versions 1.0.0 and 1.1.0 have the same tables.
-- Do not edit.

CREATE TABLE app_settings (
  `key` VARCHAR(100) NOT NULL,
  value TEXT NOT NULL,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (`key`)
);

CREATE TABLE datasets (
  id BIGINT NOT NULL AUTO_INCREMENT,
  name VARCHAR(255) NOT NULL,
  original_filename VARCHAR(255) NOT NULL,
  size_bytes BIGINT NOT NULL,
  row_count INTEGER NOT NULL,
  rejected_rows INTEGER NOT NULL,
  product_count INTEGER NOT NULL,
  category_count INTEGER NOT NULL,
  date_min DATE NOT NULL,
  date_max DATE NOT NULL,
  total_units FLOAT NOT NULL,
  column_mapping JSON NOT NULL,
  preprocessing JSON NOT NULL,
  warnings JSON NOT NULL,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (id)
);

CREATE TABLE monthly_sales (
  id BIGINT NOT NULL AUTO_INCREMENT,
  dataset_id BIGINT NOT NULL,
  scope VARCHAR(255) NOT NULL,
  month DATE NOT NULL,
  units FLOAT NOT NULL,
  revenue FLOAT,
  record_count INTEGER NOT NULL,
  promo_intensity FLOAT NOT NULL,
  disruption_intensity FLOAT NOT NULL,
  holiday_intensity FLOAT NOT NULL,
  PRIMARY KEY (id),
  CONSTRAINT uq_monthly_scope_month UNIQUE (dataset_id, scope, month),
  FOREIGN KEY(dataset_id) REFERENCES datasets (id) ON DELETE CASCADE
);

CREATE TABLE sales_records (
  id BIGINT NOT NULL AUTO_INCREMENT,
  dataset_id BIGINT NOT NULL,
  sale_date DATE NOT NULL,
  product VARCHAR(255),
  category VARCHAR(255),
  units FLOAT NOT NULL,
  revenue FLOAT,
  note VARCHAR(500),
  event_label VARCHAR(20),
  event_confidence FLOAT,
  PRIMARY KEY (id),
  FOREIGN KEY(dataset_id) REFERENCES datasets (id) ON DELETE CASCADE
);

CREATE INDEX ix_sales_records_dataset_date ON sales_records (dataset_id, sale_date);

CREATE TABLE trained_models (
  id BIGINT NOT NULL AUTO_INCREMENT,
  dataset_id BIGINT NOT NULL,
  scope VARCHAR(255) NOT NULL,
  engine VARCHAR(40) NOT NULL,
  status VARCHAR(20) NOT NULL,
  use_llm_features BOOL NOT NULL,
  params JSON NOT NULL,
  metrics JSON NOT NULL,
  regressor_profile JSON NOT NULL,
  training_start DATE NOT NULL,
  training_end DATE NOT NULL,
  training_months INTEGER NOT NULL,
  duration_ms INTEGER NOT NULL,
  model_payload LONGTEXT,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  FOREIGN KEY(dataset_id) REFERENCES datasets (id) ON DELETE CASCADE
);

CREATE INDEX ix_trained_models_dataset_scope ON trained_models (dataset_id, scope);

CREATE TABLE forecasts (
  id BIGINT NOT NULL AUTO_INCREMENT,
  dataset_id BIGINT NOT NULL,
  model_id BIGINT NOT NULL,
  scope VARCHAR(255) NOT NULL,
  start_month DATE NOT NULL,
  horizon_months INTEGER NOT NULL,
  total_predicted FLOAT NOT NULL,
  engine VARCHAR(40) NOT NULL,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  FOREIGN KEY(dataset_id) REFERENCES datasets (id) ON DELETE CASCADE,
  FOREIGN KEY(model_id) REFERENCES trained_models (id) ON DELETE CASCADE
);

CREATE INDEX ix_forecasts_created ON forecasts (created_at);

CREATE TABLE forecast_points (
  id BIGINT NOT NULL AUTO_INCREMENT,
  forecast_id BIGINT NOT NULL,
  month DATE NOT NULL,
  predicted FLOAT NOT NULL,
  lower FLOAT NOT NULL,
  upper FLOAT NOT NULL,
  actual FLOAT,
  PRIMARY KEY (id),
  FOREIGN KEY(forecast_id) REFERENCES forecasts (id) ON DELETE CASCADE
);
