"""Prepare tiled's catalog before tiled starts, as dls-tiled does in production:
the grants from OPA's data (dls-tiled grants) and the instrument session
folders blueapi writes into (dls-tiled hydrate, which reads the sessions from
the graph; here they are the ones in OPA's data, all of proposal cm12345)."""

import asyncio
import json
import subprocess

from dls_tiled.grants import GrantCompiler
from dls_tiled.hydrate import hydrate
from dls_tiled.sessions import Session

CATALOG = "sqlite:////storage/catalog.db"
DATA = "/mnt/opa_data/data.json"
PROPOSAL_CODES = {12345: "cm"}

subprocess.run(["tiled", "catalog", "init", "--if-not-exists", CATALOG], check=True)


async def main():
    compiler = GrantCompiler(DATA, CATALOG)
    await compiler.run(once=True)
    data = json.load(open(DATA))["diamond"]["data"]
    sessions: dict[str, list[Session]] = {}
    for session in data["sessions"].values():
        number, visit = session["proposal_number"], session["visit_number"]
        sessions.setdefault(session["beamline"], []).append(
            Session(
                instrument=session["beamline"],
                reference=f"{PROPOSAL_CODES[number]}{number}-{visit}",
                proposal_number=number,
                visit=visit,
            )
        )
    print(await hydrate(CATALOG, sessions))


asyncio.run(main())
