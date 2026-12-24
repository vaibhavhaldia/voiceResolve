"""Container entrypoint. Only the one-shot migration has administrator credentials."""

import os
from pathlib import Path
import sys

from psycopg import sql
from psycopg.conninfo import make_conninfo

from voiceresolve.business.database import APP_ROLE, Database, connect, migrate
from voiceresolve.config import Settings


def secret(name):
    return (Path("/run/secrets") / name).read_text().strip()


def dsn(user, password):
    return make_conninfo(host="127.0.0.1", dbname="voiceresolve", user=user, password=password)


def main(command):
    Settings.from_env().validate_local_policy()
    password = secret("runtime")
    if command == "migrate":
        admin = dsn("postgres", secret("postgres"))
        migrate(admin)
        with connect(admin) as conn:
            conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(APP_ROLE), sql.Literal(password)))
        Database(dsn(APP_ROLE, password)).check()
        print("Schema and runtime role ready.")
        return
    if command == "seed":
        from voiceresolve.business.__main__ import _save_credentials
        from voiceresolve.business.provision import provision_demo
        _save_credentials(Path("/demo/access.json"), lambda: provision_demo(dsn("postgres", secret("postgres"))))
        return
    if command != "serve":
        raise SystemExit("Expected migrate, seed or serve")
    os.environ["VOICE_BYOK_VAULT_KEY"] = secret("vault")
    # Read private file mounts before permanently dropping privileges.
    os.setgroups([])
    os.setgid(10001)
    os.setuid(10001)
    import uvicorn
    from voiceresolve.business.api import create_app
    database = Database(dsn(APP_ROLE, password))
    uvicorn.run(create_app(database), host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main(*sys.argv[1:])
