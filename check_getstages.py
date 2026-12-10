"""Check real GetIdentity -> GetStages JSON exchange with 1C without changing SQLite.

Run from any directory: python check_getstages.py [--date YYYY-MM-DD].
Uses this installation's instance/settings.json and instance/workstation.json.
Does not display HTTP Basic credentials or persist the 1C reply.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from arm_identity import IdentityError, WorkstationIdentity
from arm_one_c import OneCClient, OneCError, build_envelope
from arm_settings import SettingsError, SettingsStore
from arm_stages import StageSynchronizer, StageSyncError, production_day


def _print_json(title: str, value: object) -> None:
    print(f"\n{title}")
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _call(client: OneCClient, type_: str, data: dict, user: str):
    request_id = str(uuid4())
    envelope = build_envelope(type_, data, user=user, request_id=request_id)
    _print_json(f"ЗАПРОС В 1С: {type_}", envelope)

    response = client.call(type_, data, user=user, request_id=request_id)
    print(f"\nHTTP {response.status}; Content-Type: {response.media_type}")
    _print_json(f"ОТВЕТ 1С: {type_}", response.body)
    return response


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Проверить реальные запросы GetIdentity и GetStages к 1С."
    )
    parser.add_argument(
        "--date", metavar="YYYY-MM-DD",
        help="Дата для GetStages; по умолчанию текущий производственный день из GetIdentity.",
    )
    args = parser.parse_args(argv)

    if args.date:
        if not re.fullmatch(r"\\d{4}-\\d{2}-\\d{2}", args.date):
            parser.error("--date должен иметь формат YYYY-MM-DD")
        try:
            selected_date = date.fromisoformat(args.date)
        except ValueError:
            parser.error("--date должен быть действительной календарной датой")
    else:
        selected_date = None

    instance = Path(__file__).resolve().parent / "instance"

    try:
        config = SettingsStore(instance).load()["one_c"]
        workstation_uid = WorkstationIdentity(instance).get()
        client = OneCClient(config)
        user = config.get("user_code", "")

        identity = _call(
            client, "GetIdentity", {"WorkstationUID": workstation_uid}, user,
        )
        database_uid, zone, start = StageSynchronizer._validated_identity(identity)
        day = selected_date or production_day(datetime.now(timezone.utc), start, zone)

        # PascalCase applies to the GetStages request; the response currently
        # retains Data.items (lowercase i). Nested items use UID/Name/Priority.
        stages_response = _call(client, "GetStages", {
            "DatabaseUID": database_uid,
            "WorkstationUID": workstation_uid,
            "Date": day.isoformat(),
        }, user)
        active = StageSynchronizer._validated_items(stages_response)
        total = len(stages_response.body["Data"]["items"])

        print(f"\nGetStages: OK; дата={day.isoformat()}; "
              f"этапов={total}; активных={len(active)}")
        if total == 0:
            print("Data.items=[]: формат корректен, но этапов на указанную дату нет.")
        return 0
    except (OneCError, StageSyncError, SettingsError, IdentityError,
            OSError, ValueError) as exc:
        print(f"\nОШИБКА: {getattr(exc, 'code', type(exc).__name__)}: {exc}",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
