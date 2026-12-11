"""Write the OpenAPI document (docs/openapi.json). Needs no server, database content or credentials."""
import json
import tempfile
from pathlib import Path

from talentscout.api.app import create_app
from talentscout.application.settings import AppSettings

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(AppSettings(database_url=f"sqlite:///{tmp}/openapi.db", executor_enabled=False,
                                     recruiter_tokens={"unused-token": "unused"}))
        spec = app.openapi()
        app.state.container.db.dispose()
    target = ROOT / "docs/openapi.json"
    target.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n")
    print(f"wrote {target.relative_to(ROOT)}: {len(spec['paths'])} paths")
