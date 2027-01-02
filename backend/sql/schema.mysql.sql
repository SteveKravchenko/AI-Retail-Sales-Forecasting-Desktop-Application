-- =====================================================================
-- AI Retail Sales Forecasting - MySQL 8 schema
--
-- The API creates these tables automatically on first start
-- (SQLAlchemy metadata in backend/app/models.py) and upgrades them when
-- a newer version needs it (backend/app/migrations.py). This script is
-- the equivalent DDL of the latest version, for DBAs who prefer to
-- provision the schema manually:
--
--   mysql -u root -p < backend/sql/schema.mysql.sql
-- =====================================================================

CREATE DATABASE IF NOT EXISTS retail_forecast
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Application account (change the password!)
CREATE USER IF NOT EXISTS 'rsf'@'localhost' IDENTIFIED BY 'rsf_password';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, REFERENCES
  ON retail_forecast.* TO 'rsf'@'localhost';

USE retail_forecast;

-- Uploaded CSV files and the result of their preprocessing
CREATE TABLE IF NOT EXISTS datasets (
  id                 BIGINT       NOT NULL AUTO_INCREMENT,
  name               VARCHAR(255) NOT NULL,
  original_filename  VARCHAR(255) NOT NULL,
  size_bytes         BIGINT       NOT NULL,
  row_count          INT          NOT NULL,
  rejected_rows      INT          NOT NULL,
  product_count      INT          NOT NULL,
  category_count     INT          NOT NULL,
  date_min           DATE         NOT NULL,
  date_max           DATE         NOT NULL,
  total_units        FLOAT        NOT NULL,
  column_mapping     JSON         NOT NULL,  -- canonical field -> CSV column
  preprocessing      JSON         NOT NULL,  -- GPT-2 preprocessing summary
  warnings           JSON         NOT NULL,
  created_at         DATETIME     NOT NULL,
  PRIMARY KEY (id)
) ENGINE=InnoDB;

-- Clean, typed sales rows (one per CSV line that passed validation)
CREATE TABLE IF NOT EXISTS sales_records (
  id                BIGINT       NOT NULL AUTO_INCREMENT,
  dataset_id        BIGINT       NOT NULL,
  sale_date         DATE         NOT NULL,
  product           VARCHAR(255) NULL,
  category          VARCHAR(255) NULL,      -- normalised category label
  units             FLOAT        NOT NULL,
  revenue           FLOAT        NULL,
  note              VARCHAR(500) NULL,
  event_label       VARCHAR(20)  NULL,      -- promotion | disruption | holiday | other
  event_confidence  FLOAT        NULL,
  PRIMARY KEY (id),
  KEY ix_sales_records_dataset_date (dataset_id, sale_date),
  CONSTRAINT fk_sales_records_dataset FOREIGN KEY (dataset_id) REFERENCES datasets (id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Monthly aggregates per dataset and scope ('' = all products, otherwise a category)
CREATE TABLE IF NOT EXISTS monthly_sales (
  id                    BIGINT       NOT NULL AUTO_INCREMENT,
  dataset_id            BIGINT       NOT NULL,
  scope                 VARCHAR(255) NOT NULL,
  month                 DATE         NOT NULL,
  units                 FLOAT        NOT NULL,
  revenue               FLOAT        NULL,
  record_count          INT          NOT NULL,
  promo_intensity       FLOAT        NOT NULL,  -- GPT-2 derived regressor
  disruption_intensity  FLOAT        NOT NULL,  -- GPT-2 derived regressor
  holiday_intensity     FLOAT        NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_monthly_scope_month (dataset_id, scope, month),
  CONSTRAINT fk_monthly_sales_dataset FOREIGN KEY (dataset_id) REFERENCES datasets (id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Trained forecasting models (serialised Prophet model in model_payload)
CREATE TABLE IF NOT EXISTS trained_models (
  id                 BIGINT       NOT NULL AUTO_INCREMENT,
  dataset_id         BIGINT       NOT NULL,
  scope              VARCHAR(255) NOT NULL,
  engine             VARCHAR(40)  NOT NULL,
  status             VARCHAR(20)  NOT NULL,
  use_llm_features   BOOL         NOT NULL,
  params             JSON         NOT NULL,
  metrics            JSON         NOT NULL,
  regressor_profile  JSON         NOT NULL,
  training_start     DATE         NOT NULL,
  training_end       DATE         NOT NULL,
  training_months    INT          NOT NULL,
  duration_ms        INT          NOT NULL,
  model_payload      LONGTEXT     NULL,
  created_at         DATETIME     NOT NULL,
  PRIMARY KEY (id),
  KEY ix_trained_models_dataset_scope (dataset_id, scope),
  CONSTRAINT fk_trained_models_dataset FOREIGN KEY (dataset_id) REFERENCES datasets (id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Generated forecasts (forecast history)
CREATE TABLE IF NOT EXISTS forecasts (
  id               BIGINT       NOT NULL AUTO_INCREMENT,
  dataset_id       BIGINT       NOT NULL,
  model_id         BIGINT       NOT NULL,
  scope            VARCHAR(255) NOT NULL,
  start_month      DATE         NOT NULL,
  horizon_months   INT          NOT NULL,  -- 3, 6 or 12
  total_predicted  FLOAT        NOT NULL,
  engine           VARCHAR(40)  NOT NULL,
  created_at       DATETIME     NOT NULL,
  PRIMARY KEY (id),
  KEY ix_forecasts_created (created_at),
  CONSTRAINT fk_forecasts_dataset FOREIGN KEY (dataset_id) REFERENCES datasets (id) ON DELETE CASCADE,
  CONSTRAINT fk_forecasts_model FOREIGN KEY (model_id) REFERENCES trained_models (id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS forecast_points (
  id           BIGINT NOT NULL AUTO_INCREMENT,
  forecast_id  BIGINT NOT NULL,
  month        DATE   NOT NULL,
  predicted    FLOAT  NOT NULL,
  lower        FLOAT  NOT NULL,
  upper        FLOAT  NOT NULL,
  actual       FLOAT  NULL,
  PRIMARY KEY (id),
  CONSTRAINT fk_forecast_points_forecast FOREIGN KEY (forecast_id) REFERENCES forecasts (id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Server-side settings (JSON encoded values)
CREATE TABLE IF NOT EXISTS app_settings (
  `key`       VARCHAR(100) NOT NULL,
  value       TEXT         NOT NULL,
  updated_at  DATETIME     NOT NULL,
  PRIMARY KEY (`key`)
) ENGINE=InnoDB;

-- Schema versions the database has been upgraded to (backend/app/migrations.py). Leave it empty: on its first
-- start the service recognises these tables and records their version itself.
CREATE TABLE IF NOT EXISTS schema_migrations (
  version     INT          NOT NULL,
  name        VARCHAR(200) NOT NULL,
  applied_at  DATETIME     NOT NULL,
  PRIMARY KEY (version)
) ENGINE=InnoDB;
