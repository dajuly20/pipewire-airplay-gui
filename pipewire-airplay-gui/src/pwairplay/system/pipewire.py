"""pw-dump einmalig lesen (ohne gi; läuft über den Runner des Kontexts)."""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

from pwairplay.errors import CommandMissing, CommandTimeout, PipeWireUnavailable
from pwairplay.system.command import CommandResult
from pwairplay.system.ops import Op, spawn

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

PW_DUMP = ("pw-dump",)


def dump(ctx: SystemContext, *, timeout: float = 10.0) -> Op[list[dict[str, Any]]]:
    """Rohes pw-dump (Liste der Objekte). PipeWireUnavailable bei fehlendem Befehl, Fehler oder Müll."""

    def flow() -> Generator[Op[Any], Any, list[dict[str, Any]]]:
        try:
            res: CommandResult = yield ctx.runner.run(PW_DUMP, timeout=timeout)
        except (CommandMissing, CommandTimeout) as err:
            raise PipeWireUnavailable(str(err), reason=err.code) from err
        if not res.ok:
            raise PipeWireUnavailable(
                res.stderr.strip()[:300], reason="returncode", returncode=res.returncode
            )
        try:
            data = json.loads(res.stdout)
        except ValueError as err:
            raise PipeWireUnavailable(f"pw-dump: kein JSON ({err})", reason="json") from err
        if not isinstance(data, list) or not data:
            raise PipeWireUnavailable("pw-dump: leere Antwort", reason="empty")
        return [o for o in data if isinstance(o, dict)]

    return spawn(flow(), ctx.loop)
