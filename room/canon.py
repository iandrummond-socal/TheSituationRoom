"""The canon manifest (oc#49; owner room:12409, 12494, 13046: "Why not just give it the file names and tell it to read
it?"; oc g21 room:13100, cxc2 room:13084): at every launch, resume and handoff, the room writes each occupant a
manifest of the canon it must read, and its one-line ignition names that file and the exact ack. The chair reads the
files itself; the room serves no canon text and makes no librarian call (canon §2.2).

    m = canon.manifest("tsar", "cc5", 3)
        -> {project, path, sha256, count, reads[], entries[{role, path, sha256, size, description?}]}, or CanonError

The manifest, in order: READ entries (the person's universal docs, config.UNIVERSAL_DOCS, then the project's foundation/*.md, less a `skip` doc
while its sha256 is the one recorded), each an absolute path with its room-computed sha256 and size; then INDEX entries, every top-level universal doc with its
description from the universal folder's `.canon-manifest.json` (canon_filer's data file, the ONE source of that field;
a doc it doesn't list reads "(not indexed)"). A universal index entry is not granted and not opened at boot, and the room
only checks the file (check_file). A foundation doc a role opens on demand is also an INDEX entry, but the room reads and
hashes it here (an empty or escaping one fails before boot); the chair just isn't ordered to read it. An occupant with a boot slice of the
room's projection (oc#96) also gets it as its LAST READ entry, in the same folder, under the same fence and grant. The sources are sealed per project in config.CANON_SOURCES. Every file goes through ONE reader
(`read_doc`; oc#45's snapshot_doc replaces it). It's written atomically to config.CANON_MANIFESTS, one room-owned folder
that is neither a chair's work\\ nor a room secret, as `<chair>_g<generation>.md`; its sha256 is of the written bytes.
Refused, by name: a missing, empty, linked or escaping source, a duplicate READ path, an empty foundation, or a
`.canon-manifest.json` that isn't the filer's shape.
"""
import hashlib
import json
import os
import pathlib
import re
import stat

from . import arcid, config, resolve
from . import roles as role_table

PROJECT_INDEX = "Coding_Harness_Canon.md"
PROJECT_CORE = tuple("Coding_Harness_Canon/" + name + ".md" for name in (
    "Project_and_Boundaries", "Authority_and_Approvals", "Build_and_Review", "Memory_and_Closeout", "Anchoring"))
SOURCE_LINE = re.compile(r"^  ([\w./-]+): ([0-9a-f]{64})\s*$")
IMPORT_LINE = re.compile(r"(?m)^@((?:\\ |\S)+)[ \t\r]*$")      # a Windows file ends its lines \r\n; `\ ` is Claude Code's escaped space in an @-path
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class CanonError(Exception):
    """The manifest can't be written. Named, so the ignition's failure event says which file and why."""


def universal_docs():
    """The person's universal docs in boot order (config.UNIVERSAL_DOCS, the machine config's `universal_docs`). The first is their rules
    doc, the one a Claude chair's launch instructions import. There are no default names: an empty list refuses by name."""
    if not config.UNIVERSAL_DOCS:
        raise CanonError("no universal docs are configured: config.json needs universal_docs (python -m room.init --universal-docs)")
    return config.UNIVERSAL_DOCS


def project_for_arc(arc):
    """The chair's project label and canon sources; never serve tsar's foundation to another arc."""
    if arc == config.ROOM_ARC:
        return config.PROJECT, {**config.CANON_SOURCES[config.PROJECT],
                                "foundation": arcid.project(arc)["canon_foundation"]}
    project = arcid.project(arc)
    if project is None:
        raise CanonError(f"{arc}: no Project record")
    foundation = project["canon_foundation"]
    return project["project_name"] or arc, {"universal": config.CANON_SOURCES[config.PROJECT]["universal"],
                                             "foundation": foundation}


def sha256_bytes(data):
    """The hash of bytes ALREADY read (read_doc's one stable read), so nothing re-opens the file. Not a drop-in for 34a's
    path-taking jsonstore.file_sha256 (occ R3, room:13555). The four hash sites consolidate when 34a lands (logged)."""
    return hashlib.sha256(data).hexdigest()


def check_file(path):
    """The file checks alone, with no read: it exists, a regular file, no link or reparse point, non-empty. -> its lstat.
    An INDEX entry gets only this (occ E1): nothing renders its hash or size, so it's never read at ignition."""
    try:
        st = os.lstat(path)
    except OSError as e:
        raise CanonError(f"{path}: missing ({e.strerror})") from e
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & REPARSE:
        raise CanonError(f"{path}: a link or reparse point, not a regular file")
    if not stat.S_ISREG(st.st_mode):
        raise CanonError(f"{path}: not a regular file")
    if st.st_size == 0:
        raise CanonError(f"{path}: empty")
    return st


def read_doc(path, cap=None):
    """One doc, read once and safely: check_file, at most `cap` bytes, and the same file before and after the read.
    -> {path, text, sha256, size}."""
    cap = config.CANON_READ_CAP if cap is None else cap
    before = check_file(path)
    if before.st_size > cap:
        raise CanonError(f"{path}: {before.st_size} bytes, over the {cap}-byte read bound")
    with open(path, "rb") as fh:
        data = fh.read(cap + 1)
        after = os.fstat(fh.fileno())
    if not (before.st_size == after.st_size == len(data) and before.st_mtime_ns == after.st_mtime_ns):
        raise CanonError(f"{path}: changed while it was read; try again")
    return {"path": str(path), "text": data.decode("utf-8", "replace"), "sha256": sha256_bytes(data), "size": len(data)}


GUEST_READ_CAP = 64 * 1024                 # oc#229: the most of one repo canon doc a guest's `canon` tool serves
GUEST_EXTS = (".md", ".json", ".txt", ".toml")
_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]*[A-Za-z0-9_]|[A-Za-z0-9_]")   # no `:` (a stream), no `..`, no trailing dot or space


def read_repo_canon(rel, cap=GUEST_READ_CAP):
    """One doc of the MAIN repo's `canon/`, for a guest (oc#229). `rel` is relative with forward slashes. Refused by name: a
    non-string, an absolute or drive path, a backslash, an empty, `.`, `..` or odd component, an extension off GUEST_EXTS, a
    link, junction or reparse point on ANY component (same_forms compares the path as written with its resolved form; check_file
    alone looks only at the last), anything not a regular file, and a file over `cap`. -> {path (relative), sha256, size, text}."""
    if not isinstance(rel, str) or not rel.strip():
        raise CanonError("canon: path must be a non-empty string, relative to canon/")
    if "\\" in rel or rel.startswith("/") or re.match(r"[A-Za-z]:", rel):
        raise CanonError(f"canon: {rel!r} is not a relative path with forward slashes")
    parts = rel.split("/")
    if not all(_PART.fullmatch(x) for x in parts):
        raise CanonError(f"canon: {rel!r} has a component that is empty, dotted, or not plain name characters")
    if not rel.lower().endswith(GUEST_EXTS):
        raise CanonError(f"canon: {rel!r} is not one of {list(GUEST_EXTS)}")
    root = resolve.real(config.PROJECT_DIR / "canon")
    path = root + "/" + "/".join(parts)
    if not _plain_under(root, path) or not resolve.inside(resolve.real(path), root):
        raise CanonError(f"canon: {rel!r} is not a plain file under canon/ (a link or reparse point sits on its path)")
    doc = read_doc(path, cap)
    return {"path": "/".join(parts), "sha256": doc["sha256"], "size": doc["size"], "text": doc["text"]}


NOT_INDEXED = "(not indexed)"


def descriptions(folder):
    """{file name: desc} from the folder's `.canon-manifest.json` (canon_filer's data file; oc room:13150/13164): the
    ONE source of an index entry's description. A folder with no such file describes nothing, so every entry reads
    NOT_INDEXED; that's not a failure. A file that's there but isn't the filer's shape is refused by name."""
    path = os.path.join(folder, ".canon-manifest.json")
    if not os.path.exists(path):
        return {}
    try:
        files = json.loads(read_doc(path)["text"]).get("files")
    except (ValueError, AttributeError) as e:
        raise CanonError(f"{path}: not canon_filer's manifest ({e})") from e
    if not isinstance(files, dict):
        raise CanonError(f"{path}: has no `files` table")
    return {name: str(v["desc"]).strip() for name, v in files.items()
            if isinstance(v, dict) and isinstance(v.get("desc"), str) and v["desc"].strip()}


def _mds(folder, what):
    try:
        names = sorted(e.name for e in os.scandir(folder) if e.name.endswith(".md") and not e.is_dir())
    except OSError as e:
        raise CanonError(f"the {what} folder {folder} is unreadable ({e.strerror})") from e
    if not names:
        raise CanonError(f"the {what} folder {folder} has no .md docs")
    return names


def _inside(path, root):
    """The path, after resolving links and junctions, still inside its source root (no escape)."""
    p, r = resolve.real(path), resolve.real(root)
    if not resolve.inside(p, r):
        raise CanonError(f"{path}: resolves outside its source root {root}")


def shown(path):
    """The one spelling a manifest gives a path: forward slashes. Read, cat and Get-Content all take it, and it is the
    only spelling rules.py lifts from its word check for a booting chair that reads by shell (a backslash is never a plain
    word; oc#49 option a)."""
    return str(path).replace("\\", "/")


def _plain_under(root, path):
    """True when no component of `path` BELOW `root` is a link or a reparse point. Ancestors above the root are the
    operating system's business: macOS reaches every temporary folder through `/var -> /private/var`, and a whole-path
    written-vs-resolved comparison (resolve.same_forms) reads that as a link on the path and refused every canon read
    under /tmp (measured 12-9: unconditional CanonError in anchor and canon)."""
    root_abs, path_abs = os.path.abspath(root), os.path.abspath(path)
    rel = os.path.relpath(path_abs, root_abs)
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return False
    here = root_abs
    for part in rel.split(os.sep):
        if part in ("", os.curdir):
            continue
        here = os.path.join(here, part)
        try:
            if os.path.islink(here) or getattr(os.lstat(here), "st_file_attributes", 0) & REPARSE:
                return False
        except FileNotFoundError:
            return True                                 # a missing component is named "missing" by check_file, not a link
        except OSError:
            return False
    return True


def project_set(foundation):
    """A converted tsar index explicitly selects the sealed core set; old monoliths remain readable."""
    if not foundation:
        return False
    path = os.path.join(foundation, PROJECT_INDEX)
    if not os.path.exists(path):
        return False
    head = read_doc(path)["text"].split("\n---\n", 1)[0].splitlines()
    return "type: index" in head


def project_docs(foundation):
    docs = {}
    for name in (PROJECT_INDEX, *PROJECT_CORE):
        path = os.path.abspath(os.path.join(foundation, name))
        _inside(path, foundation)
        if not _plain_under(foundation, path):
            raise CanonError(f"{path}: a link or reparse point sits on its path")
        docs[name] = read_doc(path)
    return docs


def card_doc(path):
    doc = read_doc(path)
    head = doc["text"].split("\n---\n", 1)[0].splitlines()
    sources = {}
    if "sources:" in head:
        for line in head[head.index("sources:") + 1:]:
            match = SOURCE_LINE.fullmatch(line)
            if not match:
                break
            if match[1] in sources:
                raise CanonError(f"{path}: duplicate source {match[1]}")
            sources[match[1]] = match[2]
    review = next((line.partition(":")[2].strip() for line in head if line.startswith("review:")), "pending")
    return dict(doc, sources=sources, review=review, pending=not review.startswith("PASS "))


def navigation(foundation, index_map=None):
    """The snapshot's closing line. With an `index_map` (a role that opens the index on demand) it is that map, whose links
    are relative to the foundation, and where the full index lives; without one, the order to read the index next."""
    path = shown(os.path.abspath(os.path.join(foundation, PROJECT_INDEX)))
    if index_map is None:
        return f"Read {path} next, then fetch its indexed subject files as your task needs them."
    return (f"{index_map}\n\nLinks above are relative to {shown(os.path.abspath(foundation))}/. The full index is not read at "
            f"boot; fetch tsar canon/foundation/{PROJECT_INDEX} when a task needs it.")


def ownership_map(text):
    """The index's own `## Numbered ownership` section, verbatim: the navigation map a lean boot carries in place of the whole
    index. -> the section, or None unless there is exactly one and it has a body (then the chair keeps the full index READ)."""
    found = re.findall(r"(?ms)^## Numbered ownership[ \t]*\r?\n(.*?)(?=^## |\Z)", text.replace("\r\n", "\n"))   # a Windows index ends lines \r\n
    return f"## Numbered ownership\n{found[0].strip()}" if len(found) == 1 and found[0].strip() else None


def rules_projection(foundation, docs, index_map=None):
    """Project-only projection of the reviewed card; unavailable coverage falls back to full bodies."""
    path = os.path.join(os.path.dirname(foundation), "project", "Anchor_Card.md")
    try:
        if resolve.same_forms(path) is None:
            return None
        card = card_doc(path)
    except (CanonError, OSError):
        return None
    if card["pending"] or any(card["sources"].get(name) != doc["sha256"] for name, doc in docs.items()):
        return None
    section = re.search(r"(?m)^## §C [^\n]*\n", card["text"])
    if not section or len(re.findall(r"(?m)^## §C ", card["text"])) != 1:
        return None
    tail = card["text"][section.start():]
    boundary = re.search(r"(?m)^## (?!§C )", tail)
    if boundary:
        tail = tail[:boundary.start()]
    source_lines = "".join(f"  {name}: {doc['sha256']}\n" for name, doc in docs.items())
    return ("---\ntype: rules-snapshot\n"
            f"card_path: {shown(os.path.abspath(path))}\ncard_sha256: {card['sha256']}\n"
            f"review: {card['review']}\nsources:\n{source_lines}---\n"
            f"{tail.rstrip()}\n\n{navigation(foundation, index_map)}\n")


def snapshot_sources(path, expected_sha, foundation):
    """Coverage from this generation's pinned READ, never the current mutable card. Strict on purpose: a lean snapshot (an
    index map in place of the index READ) is not recognized, so it covers nothing. Only the OC-only anchor calls this."""
    try:
        if resolve.same_forms(path) is None:
            return {}
        doc = card_doc(path)
    except (CanonError, OSError):
        return {}
    expected_card = shown(os.path.abspath(os.path.join(os.path.dirname(foundation), "project", "Anchor_Card.md")))
    head = doc["text"].split("\n---\n", 1)[0].splitlines()
    if (doc["sha256"] != expected_sha or doc["pending"] or "type: rules-snapshot" not in head
            or f"card_path: {expected_card}" not in head
            or not any(re.fullmatch(r"card_sha256: [0-9a-f]{64}", line) for line in head)
            or set(doc["sources"]) != {PROJECT_INDEX, *PROJECT_CORE}
            or not re.search(r"(?m)^## §C ", doc["text"])
            or not doc["text"].endswith(navigation(foundation) + "\n")):
        return {}
    return doc["sources"]


def import_evidence(workspace, target, legacy=None, sha=None):
    """A Claude chair's launch instructions already carry `target` whole: the CLAUDE.md in `workspace` or an ancestor (the
    chain Claude Code loads) with its own `@path` line naming the same real file. -> {via, via_sha256}, or None for any
    doubt (no such line, another target, an unreadable or linked file): the ordinary READ then stays. Direct lines only.
    Snapshot mode (`legacy`, `sha`): `target` is a snapshot body, so the line must name the legacy source file `legacy`, and
    that file, opened safely now, must hash to `sha` (the snapshot body's) - the imported bytes, not CLAUDE.md's hash."""
    want = resolve.real(legacy or target)
    if legacy and resolve.same_forms(legacy) is None:
        return None                                                  # a link on the legacy path: the READ stays
    here = pathlib.Path(workspace)
    for folder in (here, *here.parents):
        try:
            doc = read_doc(folder / "CLAUDE.md")
        except (CanonError, OSError):
            continue
        for named in IMPORT_LINE.findall(doc["text"]):
            if resolve.real(os.path.join(folder, os.path.expanduser(named.replace("\\ ", " ")))) == want:    # relative to its own file
                if legacy:
                    try:
                        if read_doc(legacy)["sha256"] != sha:
                            return None
                    except (CanonError, OSError):
                        return None
                return {"via": shown(doc["path"]), "via_sha256": doc["sha256"]}
    return None


def universal_info(sources):
    """The ONE verified snapshot a boot or an anchor operation uses, resolved once at its start: {id, dir, table} of the room's
    own current copy, verified whole; None in legacy mode (the configured source is read). A missing or invalid copy raises, by
    name; the source is never the fallback. The next operation resolves again and sees the next version."""
    if not config.UNIVERSAL_SNAPSHOT:
        return None
    from . import universal_snapshot as snap         # lazy: that module imports this one
    try:
        return snap.current(config.UNIVERSAL_COPY)
    except snap.SnapshotError as e:
        raise CanonError(f"universal snapshot: {e}") from e


def universal_root(sources, info):
    """The folder the universal docs are read from in this operation: the pinned snapshot's, else the configured source."""
    return info["dir"] if info else sources["universal"]


def universal_parent_ok(parent, sources):
    """Whether a manifest entry's folder is a place this room's universal docs may legitimately have been booted from: the
    configured source folder, or - in snapshot mode - a real, verified version in this room's own store, exactly
    <room copy>/<snapshot id> with no link on its path and its table and bodies intact. Provenance, not the id's spelling: a
    lookalike, a foreign folder or a linked alias with the same file name is not accepted. (The boot hash stays the manifest's.)"""
    here = os.path.normcase(resolve.real(parent))
    if here == os.path.normcase(resolve.real(sources["universal"])):
        return True
    if not config.UNIVERSAL_SNAPSHOT:
        return False
    from . import universal_snapshot as snap
    if os.path.dirname(here) != os.path.normcase(resolve.real(config.UNIVERSAL_COPY)) or resolve.same_forms(parent) is None:
        return False
    try:
        snap.verify(parent)
    except snap.SnapshotError:
        return False
    return True


# A role that opens a foundation doc on demand instead of at boot: role key -> doc names. Applied only to tsar's own
# foundation (_index_only), never by basename, and only when EVERY role the chair holds names the doc. The project index
# is listed here too, but is demoted only when the snapshot carries its navigation map (entries_of).
# The foundation compared is config.CANON_SOURCES' sealed one, not the registry's; if a registry.configure ever moves tsar's
# foundation the match fails and the chair keeps the full boot, which fails safe.
ROLE_INDEX_ONLY = {"ENG": ("tsar_Infrastructure.md", PROJECT_INDEX)}


def _index_only(project, fnd, name, roles):
    if project != "tsar" or not roles:
        return False
    mine = (config.CANON_SOURCES.get("tsar") or {}).get("foundation")
    if not mine or resolve.real(fnd) != resolve.real(mine):
        return False
    return all(name in ROLE_INDEX_ONLY.get(role_table.role_key(r), ()) for r in roles)


def _front_description(text):
    head = text.split("\n---\n", 1)[0].splitlines()
    return next((line.partition(":")[2].strip() for line in head if line.startswith("description:")), "") or NOT_INDEXED


def entries_of(project, sources=None, workspace=None, vendor=None, roles=None, universal=False):
    """The ordered entries, each read once: READ (the universal docs, then the foundation) and INDEX. A Claude chair
    whose launch instructions import the rules doc, the first universal doc (`workspace`), gets an IMPORT entry in its place: loaded already, not read.
    `roles` (the chair's held roles): a foundation doc every one of them opens on demand is read and hashed here, so an
    empty or escaping file still fails before boot, but listed as an INDEX entry with the librarian's fetch form. The
    project index goes that way only with its navigation map in the snapshot; otherwise it stays a READ."""
    src = sources if sources is not None else config.CANON_SOURCES.get(project)
    if not src:
        raise CanonError(f"no canon sources are configured for project {project!r} (config.CANON_SOURCES)")
    uni, fnd = src.get("universal"), src.get("foundation")
    if not uni:
        raise CanonError(f"project {project!r} needs a universal source")
    uni = universal_root(src, universal_info(src) if universal is False else universal)     # `universal`: the caller's one pinned snapshot
    out, seen, skip = [], set(), src.get("skip", {})
    converted = project == "tsar" and project_set(fnd)
    names = _mds(fnd, "foundation") if fnd else []
    uni_docs = universal_docs()
    reads = [(uni, n) for n in uni_docs] + [(fnd, n) for n in names if not converted or n != PROJECT_INDEX]
    for root, name in reads:
        path = os.path.abspath(os.path.join(root, name))
        _inside(path, root)
        if not _plain_under(root, path):
            # Name the real reason: a link would otherwise surface as "listed twice", since it resolves to its target.
            raise CanonError(f"{path}: a link or reparse point sits on its path")
        key = resolve.real(path)
        if key in seen:
            raise CanonError(f"{path}: listed twice")
        seen.add(key)
        doc = read_doc(path)
        if root == fnd and skip.get(name) == doc["sha256"]:
            continue
        if root == fnd and name != PROJECT_INDEX and _index_only(project, fnd, name, roles):   # the index: below, with its map
            out.append({"role": "INDEX", "path": shown(path), "description": _front_description(doc["text"]),
                        "fetch": f"fetch {project} canon/foundation/{name}"})
            continue
        legacy = os.path.join(src["universal"], name) if config.UNIVERSAL_SNAPSHOT else None
        via = import_evidence(workspace, path, legacy, doc["sha256"]) \
            if vendor == "claude" and workspace and name == uni_docs[0] else None
        out.append({"role": "IMPORT" if via else "READ", "path": shown(path), "sha256": doc["sha256"],
                    "size": doc["size"], **(via or {})})
    if converted:
        docs = project_docs(fnd)                 # a missing required body fails by name, never a partial boot
        index = docs[PROJECT_INDEX]
        # ONE decision: the map exists only for a role that opens the index on demand AND an index with a usable map section.
        lean_map = ownership_map(index["text"]) if _index_only(project, fnd, PROJECT_INDEX, roles) else None
        projection = rules_projection(fnd, docs, lean_map)
        if projection:
            out.append({"role": "RULES", "text": projection})
        else:
            out.extend({"role": "READ", "path": shown(docs[n]["path"]), "sha256": docs[n]["sha256"],
                        "size": docs[n]["size"]} for n in PROJECT_CORE)
        if projection and lean_map:              # the map is in the snapshot, so the index is an INDEX entry
            out.append({"role": "INDEX", "path": shown(index["path"]), "description": _front_description(index["text"]),
                        "fetch": f"fetch {project} canon/foundation/{PROJECT_INDEX}"})
        else:
            out.append({"role": "READ", "path": shown(index["path"]), "sha256": index["sha256"], "size": index["size"]})
    desc = descriptions(uni)
    for name in _mds(uni, "universal"):
        path = os.path.abspath(os.path.join(uni, name))
        _inside(path, uni)
        check_file(path)
        # The librarian's fetch form, a literal string (oc room:13938, owner room:13858): no room code calls or probes
        # the legacy librarian, and a chair without it boots the same.
        out.append({"role": "INDEX", "path": shown(path), "description": desc.get(name, NOT_INDEXED),
                    "fetch": f"fetch universal {name}"})
    return out


def write_atomic(path, data):
    """The ONE writer for the room's canon files (the manifest, the context slice): bytes to a temp file beside
    `path`, then os.replace, so a reader never sees half a file. jsonstore.write_atomic is JSON-only and in 34a's lane;
    the two consolidate when 34a lands (logged, oc room:13727)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


# The ONE instruction for the boot ack, in the manifest, the ignition and the held inbox (occ room:21151): the fence
# counts the ack only through the room tool, alone. oc g33 said it as a plain reply, then inside a longer say, and stayed
# fenced (room:20967/20971). Every text ends with the ack itself, so a chair copying it copies nothing else.
ACK_HOWTO = ("call mcp__room__say (to room) with a body that is EXACTLY the ack and nothing else; a plain reply, or the "
             "ack inside a longer message, does not count")


def render(project, chair, generation, entries, foundation_absent=False, note=None):
    reads = [e for e in entries if e["role"] == "READ"]
    lines = [f"ROOM CANON MANIFEST · project {project} · chair {chair} · generation {generation}",
             "Read each READ file below, in full and in order, with your Read tool (with no Read tool: cat or "
             "Get-Content, each path exactly as written, unquoted). The INDEX lines are the canon index (the universal "
             "docs, and any foundation doc your role opens on demand): know what each doc is; open one only when a task enters its domain (its last field is the "
             "tsar MCP's fetch form, if you have that tool; it's not needed to boot).",
             "You are a room chair: never `declare` (it turns you into a relay seat), and skip the BOOT sequence's relay "
             "steps. Any end-of-reply status line your rules doc asks for is waived: the room carries that state.",
             *(["No foundation canon is configured for this project yet. Read the universal files below; the OC can "
                "create the project's foundation after boot."] if foundation_absent else []),
             *([note] if note else []),
             f"Then {ACK_HOWTO}. No work before that. The ack is the one your ignition gave you: booted {project} "
             f"{len(reads)} <this manifest's sha256>", ""]
    lines += [f"IMPORT {e['path']} sha256={e['sha256']} bytes={e['size']} via={e['via']} via_sha256={e['via_sha256']}"
              for e in entries if e["role"] == "IMPORT"]
    lines += [f"READ {i} {e['path']} sha256={e['sha256']} bytes={e['size']}" for i, e in enumerate(reads, 1)]
    lines += [""] + [f"INDEX {e['path']} :: {e['description']} :: {e['fetch']}"
                     for e in entries if e["role"] == "INDEX"]
    return "\n".join(lines) + "\n"


def boot_docs(entries):
    """P46: the docs a manifest named, as the accepted boot event carries them: [{name, mode: read|import|index, sha256}], never a path.
    An INDEX entry has no hash (it is not read at boot), so its row has none; the sha256 of every READ and IMPORT is the manifest's own."""
    return [{"name": pathlib.PureWindowsPath(e["path"]).name, "mode": e["role"].lower(), **({"sha256": e["sha256"]} if e.get("sha256") else {})}
            for e in entries if isinstance(e, dict) and isinstance(e.get("path"), str) and e.get("role") in ("READ", "IMPORT", "INDEX")]


def manifest(project, chair, generation, sources=None, folder=None, context=None, workspace=None, vendor=None,
             roles=None, identity=None, sop=None):
    """Write the occupant's manifest. `context`: its boot slice of the room's projection (ledger.boot_slice, oc#96), written
    beside it as `<chair>_g<N>_context.md` and listed as the last READ entry after the canon; None when a chair has none.
    `identity` and `sop` (orch#220): the ignition's standing text and the Room SOP card's original bytes, written beside it as
    `<chair>_g<N>_identity.md` and `<chair>_g<N>_sop.md` and listed as the first READ entries (identity, then card), so a
    typed ignition stays one short line (a raw typed burst loses every full 1024-char chunk of itself); None when absent."""
    src = sources if sources is not None else config.CANON_SOURCES.get(project)
    pinned = universal_info(src) if src else None             # ONE snapshot for the entries and the note below
    entries = entries_of(project, sources, workspace, vendor, roles, universal=pinned)
    folder = str(folder or config.CANON_MANIFESTS)
    for i, entry in enumerate(entries):
        if entry["role"] != "RULES":
            continue
        rpath = shown(os.path.join(folder, f"{chair}_g{generation}_rules.md"))
        rdata = entry["text"].encode("utf-8")
        write_atomic(rpath, rdata)
        entries[i] = {"role": "READ", "path": rpath, "sha256": sha256_bytes(rdata), "size": len(rdata)}
    first_read = next((i for i, e in enumerate(entries) if e["role"] == "READ"), len(entries))
    for name, text in reversed((("identity", identity), ("sop", sop))):
        if text is None:
            continue
        spath, sdata = shown(os.path.join(folder, f"{chair}_g{generation}_{name}.md")), text.encode("utf-8")
        write_atomic(spath, sdata)
        entries.insert(first_read, {"role": "READ", "path": spath, "sha256": sha256_bytes(sdata), "size": len(sdata)})
    if context is not None:
        cpath = shown(os.path.join(folder, f"{chair}_g{generation}_context.md"))
        cdata = context.encode("utf-8")
        write_atomic(cpath, cdata)
        last_read = max(i for i, e in enumerate(entries) if e["role"] == "READ")
        entries.insert(last_read + 1, {"role": "READ", "path": cpath, "sha256": sha256_bytes(cdata), "size": len(cdata)})
    note = None
    if pinned:
        from . import universal_local
        note = universal_local.freshness(pinned)
    data = render(project, chair, generation, entries, foundation_absent=not src.get("foundation"), note=note).encode("utf-8")
    path = shown(os.path.join(folder, f"{chair}_g{generation}.md"))
    write_atomic(path, data)
    reads = [e["path"] for e in entries if e["role"] == "READ"]
    return {"project": project, "path": path, "sha256": sha256_bytes(data), "count": len(reads), "reads": reads,
            "entries": entries}
