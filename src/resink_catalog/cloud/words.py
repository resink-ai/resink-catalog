"""What the app and the command line say about sending to the cloud: one place, so both say the same.

Words on screen: data set, version, earlier version. Never snapshot, push or credits (the commands keep their
names), and no price or payment words: the preview is free. Sizes are decimal (1 GB = 10^9 bytes), as the service
counts them. A figure the service does not give is "not known", never 0."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .http import CloudError, RequestMaybeSent

FREE = "Free during the preview."
PREVIEW = "This is a preview. It can be offline at times. Do not send confidential data."
A_COPY = "A copy goes to the cloud. Later changes are not sent unless you send again."
NOTHING_FIRST = "Check what will be sent. Nothing is sent before you press Send."
CHECK_FIRST = "Check what will be sent."  # the command line with --yes: it does not ask
NOTHING_FIRST_CLI = "Check what will be sent. Nothing is sent before you say yes."  # the command line asks Send? [y/N]
NOTHING_CHANGED = "Nothing changed in the cloud."
MAINTENANCE = (
    "Not sent: the cloud is in maintenance right now. Send again in a few minutes. Nothing changed in the cloud."
)
CANCELLED = "Not sent. Nothing changed in the cloud."
DISK_SPACE = (
    "Not sent: the cloud is short of disk space right now, so a new upload cannot start. Nothing changed in the "
    "cloud, and the data set is safe here. Send again in an hour."
)
BLOCKED = (
    "Your access to the preview has been ended. Your organisation and its data are kept. To ask about it, write to "
    "contact@resink.ai."
)
FREE_SPACE = "To free space, write to contact@resink.ai."
TOO_LATE = "Too late to cancel: the cloud had already saved this version."
SAME = "Already in the cloud: nothing to send."
STAYS = (
    "What you sent stays in the cloud. To have it deleted, write to contact@resink.ai. Deleting a data set here does "
    "not delete it in the cloud."
)

UNITS = ((10**12, "TB"), (10**9, "GB"), (10**6, "MB"), (10**3, "KB"))


def _number(v: float) -> str:
    text = f"{v:.1f}" if v < 10 else f"{v:.0f}"
    return text.removesuffix(".0")


def size(n: int | None) -> str:
    """12 MB, 1.2 GB, 5 GB, 800 bytes."""
    if n is None:
        return "not known"
    for unit, name in UNITS:
        if n >= unit:
            return f"{_number(n / unit)} {name}"
    return "1 byte" if n == 1 else f"{n} bytes"


def size_like(n: int, like: int) -> str:
    """`n` in the unit of `like`, so a sentence compares like with like: "5 GB storage, 0.9 GB used"."""
    for unit, name in UNITS:
        if like >= unit:
            v = n / unit
            if 0 < v < 0.1:
                return size(n)  # too small to show in that unit
            return f"{_number(v)} {name}"
    return size(n)


def when(ms: int | None = None, iso: str | None = None) -> str:
    """A local date and time: 24 Dec 2026, 10:04."""
    if ms is not None:
        d = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone()
    elif iso:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    else:
        return "not known"
    return f"{d.day} {d:%b %Y, %H:%M}"


def next_utc_midnight(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    d = now.astimezone(timezone.utc).date() + timedelta(days=1)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).isoformat()


def rows(n: int | None) -> str:
    if n is None:
        return "rows not known"
    return "1 row" if n == 1 else f"{n:,} rows"


# ------------------------------------------------------------------------------------------------ the limits


def _get(d: dict | None, k: str):
    return d.get(k) if isinstance(d, dict) else None


def of(used: int, limit: int) -> str:
    """1.2 of 5 GB, 0 of 1 GB; a use too small for the limit's unit keeps its own: 3 MB of 5 GB."""
    if used == 0:
        return f"0 of {size(limit)}"
    part = size_like(used, limit)
    unit = size(limit).split(" ", 1)[1]
    if part.endswith(" " + unit):
        return f"{part.removesuffix(' ' + unit)} of {size(limit)}"
    return f"{part} of {size(limit)}"


def limits_line(uses: int, limits: dict | None) -> str:
    """This uses 112 KB. Storage: 1.2 of 5 GB used. Sent today: 0 of 1 GB."""
    out = [f"This uses {size(uses)}."]
    st, day = _get(limits, "storage"), _get(limits, "daily_push")
    lim, used = _get(st, "limit_bytes"), _get(st, "used_bytes")
    if lim is not None and used is not None:
        out.append(f"Storage: {of(used, lim)} used.")
    elif lim is not None:
        out.append(f"Storage: {size(lim)}, use not known.")
    else:
        out.append("Storage: not known.")
    dl, today = _get(day, "limit_bytes"), _get(day, "received_today_bytes")
    if dl is not None and today is not None:
        out.append(f"Sent today: {of(today, dl)}.")
    elif dl is not None:
        out.append(f"Sent today: not known, of {size(dl)} a day.")
    else:
        out.append("Sent today: not known.")
    return " ".join(out)


def never_fits(day_limit: int, name: str | None = None) -> str:
    what = f"{name} is" if name else "this data set is"
    return f"Not sent: {what} larger than the daily limit of {size(day_limit)}, so it cannot be sent in the preview."


def over_today(day_limit: int, today: int | None, resets_at: str | None) -> str:
    sent = "use today not known" if today is None else f"{size_like(today, day_limit)} sent today"
    if today == 0:
        sent = "nothing sent today"
    return (
        f"Not sent: this would go over today's sending limit ({size(day_limit)}, {sent}). "
        f"Try again after {when(iso=resets_at or next_utc_midnight())}."
    )


def over_storage(limit: int, used: int | None, adds: int) -> str:
    use = "use not known" if used is None else "nothing used" if used == 0 else f"{size_like(used, limit)} used"
    return (
        f"Not sent: this would go over the storage limit ({size(limit)}, {use}; this adds {size(adds)}). {FREE_SPACE}"
    )


def blocked(sizes: dict[str, int], limits: dict | None) -> list[str]:
    """What the review knows will be refused, said before Send (which is then off)."""
    total = sum(sizes.values())
    st, day = _get(limits, "storage"), _get(limits, "daily_push")
    out = []
    dl = _get(day, "limit_bytes")
    if dl is not None:
        big = [n for n, s in sizes.items() if s > dl]
        out += [never_fits(dl, n if len(sizes) > 1 else None) for n in big]
        free = _get(day, "free_bytes")
        if not big and free is not None and total > free:
            out.append(over_today(dl, _get(day, "received_today_bytes"), _get(day, "resets_at")))
    free = _get(st, "free_bytes")
    lim = _get(st, "limit_bytes")
    if free is not None and lim is not None and total > free:
        out.append(over_storage(lim, _get(st, "used_bytes"), total))
    return out


# ------------------------------------------------------------------------------------------------ refusals


def sign_in_again(where: str) -> str:
    return "Sign in again under Settings" if where == "app" else "Sign in again with: resink-catalog login"


def other_name(where: str) -> str:
    return "Send this one under another name." if where == "app" else "Send it under another name with --to NAME."


def went_wrong(local: str) -> str:
    """An error of this computer, not a refusal of the cloud: said plainly; the detail is in the log."""
    return f"Not sent: something went wrong on this computer while sending {local}. Send again."


def part_saved(why: str, local: str) -> str:
    """A transfer the cloud stopped after it had saved part of it: never "Nothing changed in the cloud"."""
    return f"{why} The cloud saved part of {local}; send again to send the rest."


def choose_name(e: CloudError, *, cloud: str, local: str, where: str = "app") -> str:
    """Before sending: the name is taken. A question, not a failure, since nothing was sent."""
    p = e.problem or {}
    cloud = p.get("cloud_table") or cloud
    how = f"Choose another name for {local}." if where == "app" else f"Choose another name for {local} with --to NAME."
    if e.code == "name_taken":
        return f"{p.get('first') or 'Another data set'} already uses the name {cloud} in the cloud. {how}"
    return f"The cloud already has a different data set named {cloud}. {how}"


def bad_name(name: str) -> str:
    return (
        f"{name} cannot be a name in the cloud. Use letters, digits and _, starting with a letter or _, "
        "at most 128 characters."
    )


def and_nothing_changed(why: str) -> str:
    """A refusal before anything was saved, with "Nothing changed in the cloud." said once."""
    return why if NOTHING_CHANGED in why else f"{why} {NOTHING_CHANGED}"


def refused(e: CloudError, *, where: str = "app", workspace: str = "", cloud: str = "", local: str = "") -> str:
    """The reason a data set was not sent, and what to do, in one or two sentences, without "Not sent" doubled."""
    p, code = e.problem or {}, e.code
    again = (
        "Sign out and sign in again under Settings"
        if where == "app"
        else "Run resink-catalog logout, then resink-catalog login"
    )
    neutral = f"Not sent: the cloud refused this. {again}; if it happens again, ask an owner of the organisation."
    if code == "cancelled":
        return CANCELLED
    if str(e).startswith("no such table:"):
        return f"Not sent: there is no data set {local} here."
    if code == "forbidden":
        if p.get("reason") == "role":
            return (
                "Not sent: your role in this organisation may not send data. Ask an owner of the organisation for "
                "that right."
            )
        if p.get("reason") == "device_revoked":
            return f"Not sent: the cloud refused this computer. {sign_in_again(where)}."
        if p.get("reason") == "blocked":
            return f"Not sent. {BLOCKED}"
        return neutral
    if "not signed in" in str(e):
        where_ = "under Settings" if where == "app" else "with: resink-catalog login"
        return f"Not sent: this computer is not signed in. Sign in {where_}, then send again."
    if code in ("unauthenticated", "invalid_grant"):
        return f"Not sent: your sign-in has expired. {sign_in_again(where)}, then send again."
    if code == "session_expired" or p.get("title") == "push expired":
        return (
            "Not sent: the cloud stopped waiting for this transfer. Send again; parts already sent are not sent twice."
        )
    if code == "not_saved":
        return f"Not sent: the cloud did not save {local or 'it'}."
    if code == "storage_ceiling":
        if isinstance(p.get("detail"), str) and p["detail"].strip():  # the service's own sentence, as it is
            return f"Not sent. {p['detail'].strip()}"
        return over_storage(p.get("ceiling_bytes") or 0, p.get("used_bytes"), p.get("incoming_bytes") or 0)
    if code == "daily_limit":
        return over_today(p.get("limit_bytes") or 0, p.get("received_today_bytes"), p.get("resets_at"))
    if code == "push_too_large":
        return never_fits(p.get("limit_bytes") or 0)
    if code == "workspace_paused":
        return f"Not sent: the workspace {workspace or ''} is paused. Ask an owner of the organisation.".replace(
            "  ", " "
        )
    if code == "not_found" and workspace:
        return (
            f"Not sent: the cloud has no workspace {workspace} for this computer. {sign_in_again(where)} and choose "
            "another one."
        )
    if code == "workspace_deleted":
        return f"Not sent: the workspace {workspace} was deleted. {sign_in_again(where)} and choose another one."
    if code == "table_exists":
        return (
            f"Not sent: the cloud already has a different data set named {cloud}. It was not overwritten. "
            f"{other_name(where)}"
        )
    if code == "name_taken":
        return (
            f"Not sent: {p.get('first') or 'another data set'} already has the name {p.get('cloud_table') or cloud} "
            f"in the cloud. It was not overwritten. {other_name(where)}"
        )
    if code == "push_in_progress":
        return (
            f"Not sent: {cloud} is being sent to the cloud right now, from here or from another data set with "
            "that name. Send again when that has finished."
        )
    if code == "history_diverged":
        return (
            f"Not sent: the cloud's copy of {cloud} comes from an earlier history of this data set (for example "
            f"after a restore). It was not overwritten. {other_name(where)}"
        )
    if code == "schema_conflict":
        return (
            f"Not sent: a column changed in a way the cloud's copy of {cloud} cannot follow. It was not overwritten. "
            f"{other_name(where)}"
        )
    if code == "local_only":
        return (
            f"Not sent: {local} is kept on this computer only, as you answered for one of its files. "
            f"{other_name(where)}"
        )
    if code == "unsupported_table_feature":
        return f"Not sent: the cloud cannot take this data set yet ({p.get('feature', '')})."
    if code == "unavailable" and p.get("reason") == "disk_space":
        return DISK_SPACE
    if code == "unavailable" and p.get("reason") == "maintenance":  # the nightly backup, longer than the client waits
        return MAINTENANCE
    if code in ("rate_limited", "staging_full", "unavailable", "unreachable") or str(e).startswith(
        ("cannot reach", "gave up")
    ):
        return "Not sent: the cloud could not be reached. Check the connection and send again."
    if isinstance(e, RequestMaybeSent):
        return "Not sent: the connection broke. Check the connection and send again."
    title, detail = p.get("title"), p.get("detail")
    if title:
        return f"Not sent: {title}{': ' + detail if detail else ''}".rstrip(".") + "."
    return f"Not sent: {e}".rstrip(".") + "."
