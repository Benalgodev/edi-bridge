-- Schéma du hub. Rejouable : chaque instruction est idempotente.

CREATE TABLE IF NOT EXISTS message (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),   -- sert aussi d'identifiant de corrélation
    source        text  NOT NULL,                               -- odoo, sap, edifact, edifact-orders
    business_key  text  NOT NULL,                               -- société + numéro de facture
    payload       jsonb NOT NULL,                               -- tel que reçu de l'ERP
    payload_hash  bytea NOT NULL,
    state         text  NOT NULL DEFAULT 'received'
                  CHECK (state IN ('received', 'mapped', 'validated', 'delivered', 'accepted', 'refused', 'failed', 'quoted')),
    ubl           bytea,
    external_id   text,                                         -- identifiant attribué par la plateforme
    received_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (source, business_key)                               -- première barrière contre les doublons
);

-- Base déjà créée avant l'état « quoted » (commande devenue devis) : on remplace la contrainte.
ALTER TABLE message DROP CONSTRAINT IF EXISTS message_state_check;
ALTER TABLE message ADD CONSTRAINT message_state_check
    CHECK (state IN ('received', 'mapped', 'validated', 'delivered', 'accepted', 'refused', 'failed', 'quoted'));

-- Un job = la prochaine étape d'un message. Il disparaît quand l'étape est validée.
CREATE TABLE IF NOT EXISTS job (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id   uuid NOT NULL REFERENCES message ON DELETE CASCADE,
    step         text NOT NULL,
    run_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempts     int  NOT NULL DEFAULT 0,                       -- nombre d'échecs
    lease_token  bigint NOT NULL DEFAULT 0,                     -- change à chaque prise : écarte les workers zombies
    leased_until timestamptz,
    dead         boolean NOT NULL DEFAULT false,
    last_error   text,
    UNIQUE (message_id, step)
);
CREATE INDEX IF NOT EXISTS job_due ON job (run_at) WHERE NOT dead;

-- Journal d'audit, en ajout seul.
CREATE TABLE IF NOT EXISTS event (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id uuid NOT NULL REFERENCES message,
    at         timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind       text NOT NULL,
    detail     jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS event_message ON event (message_id, id);

CREATE OR REPLACE FUNCTION event_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'le journal est en ajout seul';
END $$;
CREATE OR REPLACE TRIGGER event_no_rewrite BEFORE UPDATE OR DELETE OR TRUNCATE ON event
    FOR EACH STATEMENT EXECUTE FUNCTION event_append_only();

CREATE TABLE IF NOT EXISTS cursor_position (
    source   text PRIMARY KEY,
    position text NOT NULL
);
