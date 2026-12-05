-- Official delisting on 2026-11-24:
-- https://www.consob.it/documents/11973/11173223/opa_recordati_cs20261113.pdf/dfc23dfc-4cb7-6f73-90db-682cacaa141d
-- The identifier was registered after the delisting. Record when MKD
-- stopped treating it as active while preserving its historical bars.
BEGIN;
DO $$
BEGIN
    IF (SELECT count(*) FROM instrument_identifiers
        WHERE provider='yahoo' AND symbol='REC.MI' AND currency='EUR' AND mic='XMIL'
          AND instrument_id='9bc62c1d-0bd2-f7e2-720e-08be3143d6de') <> 1 THEN
        RAISE EXCEPTION 'Unexpected Recordati identity';
    END IF;
END $$;
UPDATE instrument_identifiers SET valid_to=clock_timestamp()
WHERE provider='yahoo' AND symbol='REC.MI' AND currency='EUR' AND mic='XMIL'
  AND instrument_id='9bc62c1d-0bd2-f7e2-720e-08be3143d6de' AND valid_to IS NULL
RETURNING id,instrument_id,valid_from,valid_to;
COMMIT;
