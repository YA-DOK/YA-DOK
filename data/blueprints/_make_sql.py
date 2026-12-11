"""Generates upload_4_cases.sql from the 4 JSON files."""
import json, glob, os
here = os.path.dirname(os.path.abspath(__file__))
out = ["-- YA-DOK: publish 4 test cases. Run in Supabase SQL Editor. Safe to re-run (idempotent).\nBEGIN;\n"]
for f in sorted(glob.glob(os.path.join(here, "case_0*.json"))):
    d = json.load(open(f, encoding="utf-8"))
    code = d["case_id"]
    js = json.dumps(d, ensure_ascii=False)
    out.append(f"""-- {os.path.basename(f)}
INSERT INTO cases (case_code) VALUES ('{code}') ON CONFLICT (case_code) DO NOTHING;
INSERT INTO case_versions (case_id, version_number, blueprint, published_at)
SELECT id, 1, $json${js}$json$::jsonb, now() FROM cases WHERE case_code = '{code}'
ON CONFLICT (case_id, version_number) DO UPDATE SET blueprint = EXCLUDED.blueprint, published_at = now();
UPDATE cases SET published_version_number = 1, archived_at = NULL WHERE case_code = '{code}';
""")
out.append("COMMIT;\n\n-- Verify:\nSELECT c.case_code, c.published_version_number, v.blueprint->>'schema_version' AS schema_version, v.blueprint->'meta'->>'title' AS title\nFROM cases c JOIN case_versions v ON v.case_id=c.id AND v.version_number=c.published_version_number\nWHERE c.case_code IN (" + ",".join(f"'{json.load(open(f,encoding='utf-8'))['case_id']}'" for f in sorted(glob.glob(os.path.join(here,'case_0*.json')))) + ");\n")
open(os.path.join(here, "upload_4_cases.sql"), "w", encoding="utf-8").write("".join(out))
print("sql ok")
