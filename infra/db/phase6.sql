-- Phase 6: application users for the API/UI. Safe to re-run.
-- Passwords are stored as PBKDF2-SHA256 hashes with a per-user salt, never in plain text.
-- Only the API's auth module reads this schema (agent roles have no access to it).
CREATE SCHEMA IF NOT EXISTS app;

CREATE TABLE IF NOT EXISTS app.users (
    username       text PRIMARY KEY,
    display_name   text NOT NULL,
    password_hash  text NOT NULL,
    role           text NOT NULL CHECK (role IN ('viewer', 'approver')),
    is_active      boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now()
);
