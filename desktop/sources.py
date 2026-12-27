"""Source tags: where a trade came from. "Screenshot" = its fills were read from an Orders screenshot. "Imported" = it came
from a CSV file, which earlier versions could read: nothing makes such trades any more, but a journal may hold some. The
journal sets the tags itself from the trade's fills; the editor shows them locked, so they can't be switched on or off by
hand. Both live in the tag category "Source" and are remembered by id, so renaming one in Tags > Manage tags keeps
working."""
from __future__ import annotations

TAG_CATEGORY = "Source"
SHOT_NAME, SHOT_SETTING = "Screenshot", "sync_tag_id"   # (the setting's name is from an earlier version: journals have it)
IMPORTED_NAME, IMPORTED_SETTING = "Imported", "import_tag_id"
SHOT_TIP = "Set by the journal: this trade's fills came from an Orders screenshot. It can't be switched off."
IMPORTED_TIP = "Set by the journal: this trade came from an imported CSV file. It can't be switched off."

# a fill's key says where it came from: one from a CSV file starts "csv:", everything else came from a screenshot
_SHOT_SQL = ("SELECT DISTINCT trade_id FROM trade_fills WHERE fill_key NOT LIKE 'csv:%' "
               "AND trade_id IN (SELECT id FROM trades)")
_IMPORTED_SQL = ("SELECT DISTINCT trade_id FROM trade_fills WHERE fill_key LIKE 'csv:%' "
                 "AND trade_id IN (SELECT id FROM trades)")


def source_tag_id(db, name: str, setting: str, create: bool = False) -> int | None:
    """The id of a tag that says where a trade came from. It is only created (or brought back from the archive) when
    create=True, and is then remembered by id under `setting`, so renaming it in Tags > Manage tags keeps working."""
    tags = db.tags_by_id()
    saved = db.setting(setting)
    if saved and saved.isdigit() and int(saved) in tags:
        tag = tags[int(saved)]
        if create and not tag.active:
            db.set_tag_active(tag.id, True)
        return tag.id
    found = next((t for t in tags.values() if t.category == TAG_CATEGORY and t.name == name), None)
    if found is None and not create:
        return None
    tag_id = found.id if found is not None else db.add_tag(TAG_CATEGORY, name)
    if create:
        if found is not None and not found.active:
            db.set_tag_active(tag_id, True)
        db.set_setting(setting, str(tag_id))
    return tag_id


def shot_tag_id(db, create: bool = False) -> int | None:
    """The id of the "Screenshot" tag; created (or brought back from the archive) only when create=True."""
    return source_tag_id(db, SHOT_NAME, SHOT_SETTING, create)


def import_tag_id(db, create: bool = False) -> int | None:
    """The id of the "Imported" tag, for the trades an earlier version read from a CSV file."""
    return source_tag_id(db, IMPORTED_NAME, IMPORTED_SETTING, create)


def source_tips(db) -> dict[int, str]:
    """{tag id: tooltip} for the source tags that exist."""
    out = {}
    for tag_id, tip in ((import_tag_id(db), IMPORTED_TIP), (shot_tag_id(db), SHOT_TIP)):
        if tag_id is not None:
            out[tag_id] = tip
    return out


def required(db, trade_id: int | None) -> set[int]:
    """The source tags this trade's fills call for (only tags that already exist; nothing is created here). Saving a
    trade always keeps these, whatever the editor's buttons say, so an editor opened before a tag came back (it was
    missing meanwhile) can never drop it."""
    if trade_id is None:
        return set()
    keys = [str(r[0]) for r in db.conn.execute("SELECT fill_key FROM trade_fills WHERE trade_id = ?", (trade_id,))]
    out = set()
    if any(not k.startswith("csv:") for k in keys):
        out.add(shot_tag_id(db))
    if any(k.startswith("csv:") for k in keys):
        out.add(import_tag_id(db))
    return out - {None}


def apply(db) -> set[int]:
    """Gives every trade the source tag its fills call for (a trade with both kinds of fills gets both). Only ever
    adds a tag, never removes one, and never touches anything else about a trade. Returns the trades it changed."""
    changed: set[int] = set()
    for sql, get_id in ((_SHOT_SQL, shot_tag_id), (_IMPORTED_SQL, import_tag_id)):
        trade_ids = [r[0] for r in db.conn.execute(sql)]
        if not trade_ids:
            continue
        tag_id = get_id(db)   # an archived one is used as it is (archived tags stay on trades, hidden)
        if tag_id is None:
            tag_id = get_id(db, create=True)
        have = {r[0] for r in db.conn.execute("SELECT trade_id FROM trade_tags WHERE tag_id = ?", (tag_id,))}
        missing = [t for t in trade_ids if t not in have]
        if missing:
            with db.conn:
                db.conn.executemany("INSERT OR IGNORE INTO trade_tags (trade_id, tag_id) VALUES (?, ?)",
                                    [(t, tag_id) for t in missing])
            changed.update(missing)
    return changed
