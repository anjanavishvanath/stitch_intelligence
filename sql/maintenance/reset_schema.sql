-- DESTRUCTIVE: drops every Stitch Intelligence table and all data in them.
-- Use only while the database holds test data (R&D phase).
--
-- Neon: run this as the table owner (stitch_migrator, or neondb_owner for tables built
-- before migrations), then re-run the "DB migrations" workflow (or `dbmate up`), which
-- applies sql/migrations/ from 001 onwards.
--
-- Local Docker DB without dbmate:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/maintenance/reset_schema.sql -f sql/init_schema.sql
--
-- Kept in sql/maintenance/ (not sql/) so the local Postgres container, which runs every
-- .sql file in sql/ on first start, never executes it.
--
-- Tables are listed explicitly (instead of DROP SCHEMA public) so this never touches
-- objects Neon or other tools keep in the same schema.

BEGIN;
DROP TABLE IF EXISTS operator_sessions   CASCADE;
DROP TABLE IF EXISTS pieces              CASCADE;
DROP TABLE IF EXISTS station_operations  CASCADE;
DROP TABLE IF EXISTS line_style_runs     CASCADE;
DROP TABLE IF EXISTS style_operations    CASCADE;
DROP TABLE IF EXISTS styles              CASCADE;
DROP TABLE IF EXISTS line_stations       CASCADE;
DROP TABLE IF EXISTS operators           CASCADE;
DROP TABLE IF EXISTS lines               CASCADE;
DROP TABLE IF EXISTS devices             CASCADE;
DROP TABLE IF EXISTS machines            CASCADE;
DROP TABLE IF EXISTS provisioning_tokens CASCADE;
DROP TABLE IF EXISTS invitations         CASCADE;
DROP TABLE IF EXISTS refresh_tokens      CASCADE;
DROP TABLE IF EXISTS users               CASCADE;
DROP TABLE IF EXISTS organizations       CASCADE;
DROP TABLE IF EXISTS schema_migrations   CASCADE;  -- dbmate's applied-migrations ledger
COMMIT;
