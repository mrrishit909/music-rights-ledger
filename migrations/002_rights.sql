-- Domain model. Names follow the blueprint's schema; additions are marked (+).

CREATE TABLE catalogs (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants UNIQUE, name text NOT NULL, model_seed int NOT NULL, created_at timestamptz NOT NULL DEFAULT now());   -- (+) seed
SELECT enable_tenant_rls('catalogs');

CREATE TABLE parties (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, name text NOT NULL, party_type text NOT NULL, ipi text, sim_index int);   -- (+)
SELECT enable_tenant_rls('parties');

CREATE TABLE works (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, iswc text, title text NOT NULL, duration_s numeric, title_key text NOT NULL, sim_index int, UNIQUE (tenant_id, iswc));   -- (+) normalised title
SELECT enable_tenant_rls('works');

CREATE TABLE recordings (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, work_id uuid NOT NULL REFERENCES works, isrc text NOT NULL, title text NOT NULL, artist text NOT NULL, fingerprint bytea, title_key text NOT NULL, artist_key text NOT NULL, duration_s numeric, sim_index int,   -- (+) keys, index; the fingerprint holds the landmark count, the hashes live in memory
  UNIQUE (tenant_id, isrc));
SELECT enable_tenant_rls('recordings');

CREATE TABLE contracts (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, label_id uuid NOT NULL REFERENCES parties, artist_id uuid NOT NULL REFERENCES parties, recording_id uuid NOT NULL REFERENCES recordings, artist_share numeric NOT NULL, advance numeric NOT NULL, recouped numeric NOT NULL DEFAULT 0, sim_index int);   -- (+)
SELECT enable_tenant_rls('contracts');

CREATE TABLE rights_claims (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, asset_type text NOT NULL CHECK (asset_type IN ('work', 'recording')), asset_id uuid NOT NULL, party_id uuid NOT NULL REFERENCES parties, right_type text NOT NULL, territory text NOT NULL, valid_from date, valid_to date,
  share numeric NOT NULL CHECK (share >= 0 AND share <= 1), contract_id uuid REFERENCES contracts, except_territories text[] NOT NULL DEFAULT '{}', source text NOT NULL DEFAULT 'catalog', created_by uuid, created_at timestamptz NOT NULL DEFAULT now());   -- (+) carve-outs, provenance
SELECT enable_tenant_rls('rights_claims');
CREATE INDEX rights_claims_asset ON rights_claims (tenant_id, asset_type, asset_id, right_type);

CREATE TABLE usage_events (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, source text NOT NULL, external_asset text NOT NULL, occurred_at timestamptz NOT NULL, territory text NOT NULL, units numeric NOT NULL, gross_revenue numeric NOT NULL, matched_recording uuid REFERENCES recordings, match_confidence numeric,
  reported_isrc text, reported_title text, reported_artist text, match_how text, match_status text NOT NULL, import_id uuid NOT NULL, duplicate_of uuid, line_no int);   -- (+) what the file said, how it matched, the import batch, duplicates
SELECT enable_tenant_rls('usage_events');
CREATE INDEX usage_events_import ON usage_events (tenant_id, import_id);

CREATE TABLE royalty_entries (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, usage_id uuid NOT NULL REFERENCES usage_events, party_id uuid REFERENCES parties, amount numeric NOT NULL, currency text NOT NULL DEFAULT 'USD', rule_version text NOT NULL, status text NOT NULL,
  right_type text NOT NULL, note text, run_id uuid NOT NULL);   -- (+) right, why, which calculation run
SELECT enable_tenant_rls('royalty_entries');
CREATE INDEX royalty_entries_party ON royalty_entries (tenant_id, party_id, status);

CREATE TABLE disputes (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, asset_id uuid NOT NULL, opened_at timestamptz NOT NULL DEFAULT now(), reason text NOT NULL, status text NOT NULL DEFAULT 'open', evidence jsonb NOT NULL,
  asset_type text NOT NULL, right_type text NOT NULL, opened_by uuid, resolved_at timestamptz);   -- (+)
SELECT enable_tenant_rls('disputes');
