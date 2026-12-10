r"""The path resolver: where a chair's call would actually reach, judged by resolved path, never by text.

    resolve(kind, paths, command, cwd, workspace) -> {verdict, judged: [(token, resolved, root)]}

`kind` is the call's class, read | write | shell, never a vendor's tool name: the Claude and Codex
adapters both feed it, so the room has one judge. The verdict is the worst of the tokens:

    secret    a token resolves inside a room secret                        -> the caller denies
    hidden    a wildcard over a secret, an ancestor of one, or outside     -> the caller denies: an
              the workspace                                                   expansion nobody can see
                                                                              is not one anyone can approve
    unparsed  the command would not tokenise, names a variable we cannot   -> the caller escalates, and
              expand, or a path is a network share or a device              no read rule allows it
    outside   a token resolves outside the projects tree                   -> rules.toml decides (a write asks)
    in_tree   every token resolves inside the chair's workspace or         -> rules.toml decides
              anywhere else in the projects tree

Three roots: the chair's WORKSPACE, PROJECTS (the machine's configured projects root, else only this room's own project
folder and its proven sibling worktrees root; never an assumed C:\projects), and the SECRETS (`state\` and every
chair directory under the chairs root except its `work\`, for this room and every registered room). A secret is
carved out of both trees. Every token is resolved the same way: `~` and the home
variables expanded; the Win32 forms that name a local disk (`\\?\C:\`, `\\.\C:\`, `\??\C:\`,
`\\?\UNC\localhost\C$\`, `\\localhost\C$\`, `\\<this machine>\C$\`) rewritten to the drive path they
reach; joined to cwd, normalised, then `realpath`, so a junction inside the workspace that points at
`state\` is judged at `state\`. Any other share or device path is never guessed at: it is unparsed.
Existence is irrelevant: a path that does not exist is judged by where it would be. Shell words are
unquoted by the tokenizer; a read or write tool's path is taken as given.
"""
import os
import pathlib
import re
import shlex
import socket
import sys

from . import config, registry, service, userdirs

# An unmatched bracket is literal; stars and question marks still expand on their own.
GLOB_CHARS = re.compile(r"[*?]|\[[^\]]*\]|\{[^}]*\}")
# chair_work's fail-closed shapes (oc#37, Fable room:10798). SUBSTITUTION: any character that can make a shell run or
# expand something inside a token (bash and PowerShell `$`, backticks, parens; cmd `%` and `!`; separators and
# redirects), even inside quotes. DRIVE_RELATIVE: `C:x`, whose base is the process's per-drive cwd, not ours.
SUBSTITUTION = re.compile(r"[$`()%!;|&<>\r\n]")
# Fable A1/A2, oc room:11979: a lifted token must be a PLAIN path word, as written. A comma is a PowerShell array (two
# paths in one word); a backslash, or a quote inside or around the word, is a join that bash or pwsh reads differently
# from this tokenizer. Any of them, and the word is judged whole, as it was before oc#37.
# `{` `}`: bash brace expansion. `room/{r..r}oom.toml` is room/room.toml to bash and a literal decoy file to a stat, so
# a brace word is never plain, for every caller (Fable on oc#34b r4; oc room:19208).
NOT_PLAIN = re.compile(r"[\\\"',;`{}]")
# A word STARTING with one of these is not a plain path (Fable, cc1 room:13083; occ room:13097): `~user` is that user's
# home in bash (_expand knows only `~` and `~/`), `@` a pwsh splat, `#` a bash comment, `^` a cmd escape.
NOT_PLAIN_START = "~@#^"


def plain_word(word):
    """True when a raw shell word (quotes and all, as the command spells it) could be a lifted work/ path at all. The
    one owner of that test: chair_work and rules._chair_work_removed both call it."""
    return (bool(word) and word[0] not in NOT_PLAIN_START and not SUBSTITUTION.search(word)
            and not NOT_PLAIN.search(word))


# oc#273: a run of an ABSOLUTE drive path inside a shell command, wherever the tokenizer put the word boundaries. It starts
# at a word start (after white space, a quote, `(` `=` `,` `;` `|` `&` `<` `>`) and stops at white space, a quote, a
# backtick, an operator, a bracket or an expansion character. Bash also reads `/c/x` as C:/x, and a backslash there is an
# escape, so its runs are forward-slash only.
_RUN_START = r"""(?<![^\s'"(=,;|&<>])"""
_RUN_BODY = r"""[^\s"'`;|&<>(),$%!*?\[\]{}"""
PS_RUN = re.compile(_RUN_START + r"([A-Za-z]:[\\/]" + _RUN_BODY + r"]*)")
BASH_RUN = re.compile(_RUN_START + r"((?:[A-Za-z]:|/[A-Za-z](?=/))/" + _RUN_BODY + r"\\]*)")
# POSIX has no drive: an absolute path run is simply one that starts at `/`. PowerShell keeps a backslash
# literal there; Bash reads it as an escape, so its run stops at one (the same caution as the msys form).
POSIX_RUN = re.compile(_RUN_START + r"(/" + _RUN_BODY + r"]*)")
POSIX_BASH_RUN = re.compile(_RUN_START + r"(/[^\s\"'`;|&<>(),$%!*?\[\]{}\\]*)")
_RUN_END = frozenset(" \t\r\n),;|&<>")


def path_runs(command, msys=False):
    """(start, end, path) of every drive-path run in `command` that is a word of its own: quoted on both sides by the same
    quote, or bare and followed by white space, `)` `,` `;` `|` `&` `<` `>` or the end. A run followed by an expansion
    character, a bracket, a wildcard or a quote that opens more of the word is left out: the caller then meets it as it
    always did. `path` is the Windows spelling (`/c/x` -> `c:/x`). Judging where a run lies is the caller's."""
    out = []
    pattern = ((BASH_RUN if msys else PS_RUN) if os.name == "nt"
               else (POSIX_BASH_RUN if msys else POSIX_RUN))
    for m in pattern.finditer(command):
        start, end = m.span(1)
        before = command[start - 1] if start else ""
        after = command[end] if end < len(command) else ""
        if before and before in "'\"":
            # A closing quote must end the word, and the opening one must start it: `"<run>"/../y` and `x"<run>"` are
            # one word in bash.
            outer = command[start - 2] if start > 1 else ""
            beyond = command[end + 1] if end + 1 < len(command) else ""
            ok = (after == before and (not beyond or beyond in _RUN_END)
                  and (not outer or outer in _RUN_END or outer in "(="))
        else:
            ok = not after or after in _RUN_END
        if ok:
            text = m.group(1)
            # Git Bash's `/c/x` is C:/x; on POSIX `/c/x` is just a path and must not become a drive spelling.
            out.append((start, end, text[1] + ":" + text[2:] if os.name == "nt" and text[0] == "/" else text))
    return out


DRIVE_RELATIVE = re.compile(r"^[a-z]:(?![\\/])", re.I)
HOME_VARS = ("home", "userprofile")
VARIABLE = re.compile(r"%([a-z_]\w*)%|\$(?:env:)?\{?([a-z_]\w*)\}?", re.I)
RANK = ("in_tree", "outside", "unparsed", "hidden", "secret")
# Where a token landed. Callers compare against these, never against display text.
WORKSPACE, SECRET, OUTSIDE, HOLDS_SECRET = "workspace", "secret", "outside", "outside, holds a room secret"
PROJECTS = "projects"      # in the projects tree but not the chair's own workspace: in_tree for every rule except `own_tree`
IN_TREE = (WORKSPACE, PROJECTS)
# One root every chair may reach: the env override (tests, scratch), else the machine config's `projects_root`, else None, and
# then Roots takes this room's own tree (_own_tree). No silent default: another person's C:\projects is not ours to include.
PROJECTS_ROOT = os.environ.get("ROOM_PROJECTS_ROOT") or config.PROJECTS_ROOT_CFG
NOT_A_PATH = "unparsed (a network share or a device, not judged)"
DEVICE = re.compile(r"^(?:[\\/]{2}[?.]|\\\?\?)[\\/]")            # \\?\  \\.\  //?/  //./  \??\
SHARE = re.compile(r"^[\\/]{2}([^\\/]+)[\\/]([^\\/]+)(.*)$", re.S)
LOCAL_HOSTS = frozenset(h for h in ("localhost", "127.0.0.1", "::1", "[::1]", socket.gethostname().lower(),
                                    os.environ.get("COMPUTERNAME", "").lower()) if h)


def local_form(path):
    """The drive path a Win32 path form reaches on this machine, or None when it is a network share or a
    device that this resolver will not judge. An ordinary path comes back unchanged."""
    m = DEVICE.match(path)
    if m:
        rest = path[m.end():]
        if re.match(r"unc[\\/]", rest, re.I):
            path = "\\\\" + rest[4:]                                  # \\?\UNC\host\share\... is a share
        elif re.match(r"[a-z]:([\\/]|$)", rest, re.I):
            return rest
        else:
            return None                                              # \\?\GLOBALROOT, \\.\pipe, a volume GUID
    m = SHARE.match(path)
    if m:
        host, share, tail = m.groups()
        if host.lower() in LOCAL_HOSTS and re.fullmatch(r"[a-z]\$", share, re.I):
            return share[0] + ":" + (tail or "\\")                   # the admin share: the local disk
        return None
    return path


def _canon(p):
    """Lower case, forward slashes, absolute: the one form every comparison here uses."""
    return os.path.normcase(os.path.abspath(p)).replace("\\", "/")


def real(p):
    return _canon(os.path.realpath(p))


def same_forms(path):
    """(written, resolved) for a path whose spelling as written (normalised, no link followed) IS its resolved form, so
    no link, junction or reparse point sits on it; else None. The ONE public written-vs-resolved pair (oc room:16965 R-A):
    the boot lift (rules.py), the ROUTINE seam, and snapshot.snapshot_doc's link check (oc#45). chair_work and
    chair_work_path do NOT use it: they judge owner equality through _work_owner, not path equality (oc 17545)."""
    written, resolved = _canon(os.path.normpath(path)), real(path)
    return (written, resolved) if written == resolved else None


def inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def work_of(chairs, chair):
    """A chair's work tree under the (canonical) chairs root: the one spelling the secret carve-out and chair_work share
    (occ W2), so what is a secret and what is a chair's work can never drift apart."""
    return f"{chairs}/{chair}/work"


def _homes():
    """(state, chairs) of every registered room, read fresh each call so a room created a minute ago is covered at once.
    An unreadable registry raises registry.RegistryError: another room's secrets can't be located, so resolve() refuses
    the call by name rather than treat the error as "no other rooms". A removed room's home stays fenced: registry.homes() reads the
    live and the retired homes in one validated snapshot. The builtin Steward's home, %LOCALAPPDATA%\\TSaR\\rooms\\steward, has no
    registry row and is fenced the same way, in each spelling it can be reached at (P23-2 plan r3 §1.4)."""
    return [(real(str(pathlib.Path(h) / "state")), real(str(pathlib.Path(h) / "chairs"))) for h in (*registry.homes(), *steward_homes())]


def steward_homes():
    """The builtin Steward's home, %LOCALAPPDATA%\\TSaR\\rooms\\steward, as canonical paths in each spelling it can be reached at. It has
    no registry row; _homes fences it, and worktrees.root keeps a sibling worktrees root off it (P46-7 F3)."""
    return _product_dirs(os.path.join("rooms", service.ID))


def key_roots():
    """The product's machine-level key store (oc#285 S1), %LOCALAPPDATA%\\TSaR\\keys, as the canonical paths it can be reached
    at. Derived from the process's profile, never from a call's text; the profile-relative spelling is always one of them,
    so a LOCALAPPDATA pointed elsewhere cannot hide the store. It belongs to no room and holds a deploy key per repo.
    Deploy keys only: this is what the key store itself reads, so nothing else is ever appended here (see secret_roots)."""
    return _product_dirs("keys")


def _product_dirs(leaf):
    """%LOCALAPPDATA%\\TSaR\\<leaf> as canonical paths: the profile-relative spelling always, plus LOCALAPPDATA when set.
    On POSIX the canonical spelling is the platform data dir LOCALAPPDATA binds to (room/userdirs): `~/AppData/Local` is a
    Windows shape, and writing it into a Mac's home would put the profile in two places at once (measured 12-9: first run
    wrote switchboard_secret under ~/AppData/Local while install used ~/Library/Application Support)."""
    windows_shape = os.path.join(os.path.expanduser("~"), "AppData", "Local", "TSaR", leaf) \
        if sys.platform == "win32" else os.path.join(userdirs.local_appdata(), "TSaR", leaf)
    spots = [windows_shape]
    if os.environ.get("LOCALAPPDATA"):
        spots.append(os.path.join(os.environ["LOCALAPPDATA"], "TSaR", leaf))
    return tuple(dict.fromkeys(real(s) for s in spots))


def pairing_dir():
    """The machine's Telegram pairing folder (oc#289 12a) as a Path: the one secret_roots fences, in its profile spelling."""
    return pathlib.Path(_product_dirs("telegram_secret")[0])


def switchboard_secret_dir():
    """The switchboard's credential folder (P21-1 contract §4), %LOCALAPPDATA%\\TSaR\\switchboard_secret, as a Path in its
    profile spelling: the one secret_roots fences, and the only place room.switchboard_creds reads a token from."""
    return pathlib.Path(_product_dirs("switchboard_secret")[0])


def gh_config_dir():
    """The product's own gh login folder (GH_CONFIG_DIR for the switchboard's Gh), switchboard_secret\\gh as a Path in its profile
    spelling: inside the fenced secret root, so every role is denied it (_key_root_hit runs ahead of an OC holder's open tools).
    Refuses to answer for a path the fence would not cover."""
    folder = switchboard_secret_dir() / "gh"
    if not any(inside(real(str(folder)), root) for root in secret_roots()):
        raise RuntimeError("the gh config folder is not inside a fenced secret root")
    return folder


def registry_files():
    """The machine registry (cold review R7), %LOCALAPPDATA%\\TSaR\\machine\\rooms.json, as canonical paths in each spelling it
    can be reached at, plus the file this process actually reads (registry.PATH, which ROOM_REGISTRY can move). Derived from the
    process, never from a call's text. It names every room's secret home, the frame image and the bearer ports, so rules.py
    judges a write to it as a config surface: for every vendor, shell or structured, one plain @OC ask."""
    spots = [os.path.join(d, "rooms.json") for d in _product_dirs("machine")] + [str(registry.PATH)]
    return tuple(dict.fromkeys(real(s) for s in spots))


def steward_dir():
    """The Steward's settings folder (orch#66), %LOCALAPPDATA%\\TSaR\\steward, as a Path in its profile spelling. Not a secret, so
    not in secret_roots: every room reads its settings.json (room.steward_settings), and only the switchboard writes it."""
    return pathlib.Path(_product_dirs("steward")[0])


def ssh_dir():
    """The profile's ~/.ssh, canonical (P29-4, orch#416): SSH config and private keys. From the process's profile, never a call's text.
    git and ssh read it as processes; no chair tool needs it."""
    return real(os.path.join(os.path.expanduser("~"), ".ssh"))


def secret_roots():
    """Every secret folder no seat may reach, whatever its role (oc#289 12a-0): the deploy-key roots, then the
    machine's Telegram pairing folder, %LOCALAPPDATA%\\TSaR\\telegram_secret, which holds the bot token, then the switchboard's
    credential folder, %LOCALAPPDATA%\\TSaR\\switchboard_secret (both beside the keys, so no ancestor of C:\\projects becomes a
    secret), then the profile's ~/.ssh (P29-4, outside TSaR's own folder).
    The fence (key_reach, Roots) reads this; the key store reads key_roots, so no folder but the deploy keys ever reaches it. This is the
    room's own judgment of a chair's tool call, not an operating-system access boundary."""
    return tuple(dict.fromkeys((*key_roots(), *_product_dirs("telegram_secret"), *_product_dirs("switchboard_secret"), ssh_dir())))


def key_reach(resolved, walker=False):
    """True when a judged path reaches the key store: it lies in it, or it carries a wildcard whose fixed directory is in or
    above it, or, for a call that reads the contents of everything below its path (`walker`: a Grep, or a recursive shell
    command), it is the store or above it. Used by rules.py ahead of every role's exemptions."""
    if not resolved:
        return False
    keys = secret_roots()
    if any(inside(resolved, k) for k in keys):
        return True
    glob = GLOB_CHARS.search(resolved)
    if glob:
        cut = resolved.rfind("/", 0, glob.start())
        fixed = resolved[:cut] if cut > 0 else resolved
        return any(inside(k, fixed) or inside(fixed, k) for k in keys)
    return walker and any(inside(k, resolved) for k in keys)


def _own_tree():
    """This room's project folder, plus its sibling worktrees root when worktrees.root proves one. A refusal to prove it leaves the
    project folder alone; the chair's own workspace is judged separately. Imported here: worktrees imports this module."""
    from . import worktrees
    own = [config.PROJECT_DIR]
    try:
        own.append(worktrees.root())
    except worktrees.WorktreeRootError:
        pass
    return own


class Roots:
    """The workspace, the projects tree, and the secrets, resolved once per call. Secrets: every registered room's
    `state\\` and chair directories (but never a chair's `work\\`), this room's pair always included, and the product
    secret folders (secret_roots) whatever room asks. The projects tree is one configured root, or this room's own tree."""

    def __init__(self, workspace, state=None, chairs=None, projects=None, homes=None):
        self.keys = secret_roots()
        pairs = [(real(str(state or config.STATE)), real(str(chairs or config.CHAIRS_ROOT)))]
        self.pairs = list(dict.fromkeys(pairs + (_homes() if homes is None else [(real(s), real(c)) for s, c in homes])))
        configured = projects or PROJECTS_ROOT
        self.projects = tuple(real(str(p)) for p in ([configured] if configured else _own_tree()))
        # A workspace that contains a secret root is not a workspace: every `grep -r .` in it would read
        # the secret as "in the tree". Nothing is inside it, so every path is judged outside.
        ws = real(workspace) if workspace else None
        self.workspace = None if ws and self.holds_secret(ws) else ws

    def secret(self, p):
        if any(inside(p, k) for k in self.keys):
            return True
        for state, chairs in self.pairs:
            if inside(p, state):
                return True
            if inside(p, chairs) and p != chairs:
                name = p[len(chairs) + 1:].split("/")[0]
                if p != chairs + "/" + name and not inside(p, work_of(chairs, name)):   # its files, never its work\
                    return True
        return False

    def holds_secret(self, p):
        """A recursive read or a glob from p reaches a secret: p is above `state\\`, is the chairs root or
        above it, or is one chair's directory (its token files sit beside its work\\); or is above the key store."""
        if any(inside(k, p) and k != p for k in self.keys):
            return True
        for state, chairs in self.pairs:
            if (inside(state, p) and state != p) or inside(chairs, p):
                return True
            if inside(p, chairs) and "/" not in p[len(chairs) + 1:]:
                return True
        return False

    def root_of(self, p):
        if self.secret(p):
            return SECRET
        if self.workspace and inside(p, self.workspace):
            return WORKSPACE
        if self.holds_secret(p):
            return HOLDS_SECRET
        return PROJECTS if any(inside(p, root) for root in self.projects) else OUTSIDE


def _expand(token):
    """`~` and the home variables expand to home; any other variable makes the token unknowable."""
    home = os.path.expanduser("~")
    if token == "~" or token.startswith(("~/", "~\\")):
        token = home + token[1:]
    unknown = []

    def sub(m):
        name = (m.group(1) or m.group(2)).lower()
        if name in HOME_VARS:
            return home
        unknown.append(m.group(0))
        return m.group(0)

    return VARIABLE.sub(sub, token), unknown


class Unsupported(ValueError):
    """A word whose quoting this tokenizer will not read (Bash `$'..'`): the caller refuses it by name, never guesses."""


def _dequote(word, msys=False, *, powershell_check=False):
    """The text a shell hands the program for one RAW word: the active quote delimiters go and the other quote is literal
    inside it. Bash (msys): a backslash escapes the next character outside quotes and, inside double quotes, only before
    `$`, a backtick, `"` or `\\`; single quotes keep everything. PowerShell: a backslash is literal (it is the path
    separator), a backtick escapes the next character, and `''` or `""` inside the matching quote is a literal quote.
    Expansions are not evaluated (VARIABLE and the text checks meet them); an unterminated quote keeps what it opened.
    Raises Unsupported for Bash `$'..'` and `$".."`. The opt-in PowerShell check refuses unsupported Unicode quotes
    and unquoted parameter dashes before shell resolution; it uses this same quote/escape walk."""
    if powershell_check and any("\u2018" <= c <= "\u201e" for c in word):
        raise Unsupported("Unicode PowerShell quote; resubmit with ASCII quotes")
    out, i, quote, n = [], 0, None, len(word)
    word_start = True
    while i < n:
        c, nxt = word[i], word[i + 1] if i + 1 < n else ""
        if powershell_check and quote is None and word_start and c in "\u2013\u2014\u2015":
            raise Unsupported("Unicode PowerShell parameter dash; resubmit with ASCII '-'")
        if quote == "'":
            if c != "'":
                out.append(c)
            elif not msys and nxt == "'":
                out.append(c)
                i += 1
            else:
                quote = None
        elif quote == '"':
            if c == '"':
                if not msys and nxt == '"':
                    out.append(c)
                    i += 1
                else:
                    quote = None
            elif (msys and c == "\\" and nxt in ("$", "`", '"', "\\")) or (not msys and c == "`" and nxt):
                out.append(nxt)
                i += 1
            else:
                out.append(c)
        elif c in "'\"":
            quote = c
        elif nxt and ((msys and c == "\\") or (not msys and c == "`")):
            out.append(nxt)
            i += 1
        elif msys and c == "$" and nxt in ("'", '"'):
            raise Unsupported(f"{word!r}: Bash $-quoting")
        else:
            out.append(c)
        if powershell_check:
            word_start = quote is None and (c.isspace() or c in ";&|(){}<>,")
        i += 1
    return "".join(out)


REDIRECT = re.compile(r"^(?:\d?>>?|&>>?|<)")


COMPARISON = re.compile(r"^-[ic]?(?:like|notlike|match|notmatch|eq|ne|contains|notcontains|in|notin)$", re.I)
ITEM = r"\$(?:_|psitem)(?:\.\w+)*(?:\.(?:ToLower|ToUpper)\(\)|\.Substring\(\d{1,4},\d{1,4}\))?"       # `$_.Hash.ToLower()`, `$_.Hash.Substring(0,16)`; no other call, no variable argument
PIPELINE_ITEM = re.compile(rf"^{ITEM}$", re.I)
# orch#392: a double-quoted word that is only item interpolations and inert separators (`"$($_.Hash) $($_.Path)"`). Data only as the whole body of a
# scriptblock (see _scriptblock_words); a `;`, `|`, `$` or any other text keeps the word judged.
PIPELINE_STRING = re.compile(rf'^"(?:[ \t,:=-]*\$\({ITEM}\))+[ \t,:=-]*"$', re.I)
# orch#392: the one calculated property whose braces are glued (`@{n='File';e={Split-Path $_.Path -Leaf}}`), as three words. Only
# the middle word, the pipeline item, is data; nothing else in the property is lifted.
CALC_PROPERTY = re.compile(r"@\{n='[A-Za-z]{1,20}';e=\{Split-Path \$_\.Path -Leaf\}\}", re.I)


def _scriptblock_words(raws, msys=False):
    """Indexes of the words that are a PowerShell scriptblock's own syntax, never a path: a lone `{` or `}` and, between a
    balanced pair, the pipeline item (`$_`, `$_.Prop`, `$_.Prop.ToLower()`). Bash (msys) has no scriptblock, and `-ne` there is a flag of cat or
    less, so only its lone braces (a group command) are marked. Only a fully balanced set of lone braces counts; an unmatched or
    glued brace (`{a,b}`, `{$_`) is left to the judge, which reads it as a wildcard and keeps it hidden. Two exceptions: the
    `$_.Path` inside CALC_PROPERTY's exact three words, and a PIPELINE_STRING that is the sole word between a lone `{` and a lone `}`
    (a formatting expression, never an operand: `{ Get-Content "$($_.Path)" }` stays judged). What runs
    inside the block is still judged word by word, and the verb rules still see it."""
    depth, marked = 0, set()
    calc = set() if msys else {i for i in range(1, len(raws) - 1) if CALC_PROPERTY.fullmatch(" ".join(raws[i - 1:i + 2]))}
    for i, raw in enumerate(raws):
        if depth and not msys and i and COMPARISON.match(raws[i - 1]) and raw not in ("{", "}"):
            marked.add(i)       # `-like '*x*'`: the operand of a comparison is data, not a path
        elif raw == "{":
            depth += 1
            marked.add(i)
        elif raw == "}":
            depth -= 1
            marked.add(i)
            if depth < 0:
                return calc
        elif depth and not msys and (PIPELINE_ITEM.match(raw) or (
                PIPELINE_STRING.match(raw) and raws[i - 1] == "{" and raws[i + 1:i + 2] == ["}"])):
            marked.add(i)
    return (marked if depth == 0 else set()) | calc


def _glued_words(command):
    """The command's words as lists of shlex fragments. shlex(posix=False) ends a token at every closing quote, so a
    quoted body holding a `\\"` comes back as several fragments with no white space between them: one shell word. Each
    fragment is located in `command` itself (only white space may lie between two), and fragments that touch are one
    word. Raises ValueError if a fragment cannot be placed, or on a command that will not tokenise."""
    if any(char.isspace() and char not in " \t\r\n" for char in command):
        raise Unsupported("nonstandard shell whitespace")
    lex = shlex.shlex(command, posix=False)
    lex.whitespace_split, lex.commenters = True, ""
    words, pos = [], 0
    for frag in lex:
        start = command.find(frag, pos)
        if start < 0 or command[pos:start].strip():
            raise ValueError(f"cannot place {frag!r} in the command")
        if words and start == pos:
            words[-1].append(frag)
        else:
            words.append([frag])
        pos = start + len(frag)
    return words


# orch#400: a git `--format=`/`--pretty=` value of listed placeholders and plain text is data. cmd reads `%h%x20%ad%` as variables, and
# git has no placeholder that reads a file. Not listed: %G* (gpg program), %w, %C, %<, %(, any other %x, `$`, backtick, quote.
GIT_FORMAT = re.compile(r"(?:%(?:H|h|T|t|P|p|s|f|b|B|an|ae|aE|ad|ai|aI|as|ar|at|cn|ce|cE|cd|ci|cI|cs|cr|ct|d|D|n|x20|x09)|[A-Za-z0-9 _.,:/-])+")


# The same for `date`: the `+FORMAT` operand of listed conversions and plain text is data (cmd reads `%dT%` as a variable). Only that
# one word, and only in a `date` whose other words are all `-u`/`--utc`: `date -s +%Y...` (sets the clock) is judged as before.
DATE_FORMAT = re.compile(r"\+(?:%[YmdHMSjTFsyeIpZzaAbBu]|[A-Za-z0-9 _:/.-])+")


def git_format(word):
    """Whether `word` is `--format=<v>` or `--pretty=(t)format:<v>` with a non-empty v that is all GIT_FORMAT. A bare
    `--pretty=<name>` may name a config alias that holds any placeholder, so it is not data."""
    flag, _, value = word.partition("=")
    if flag == "--pretty":
        head, colon, value = value.partition(":")
        flag = "--format" if colon and head in ("format", "tformat") else ""
    return flag == "--format" and "%" in value and bool(GIT_FORMAT.fullmatch(value))


# curl flags whose value is a host list or a format string, not a path (oc#254). Two values still reach a file and stay judged:
# `@file` (read the format from it) and a format holding `%output{` (write to the named file, `%output{>>name}` appends).
CURL_DATA_FLAGS = frozenset({"--noproxy", "-w", "--write-out"})

SEARCH_SHORT = {"rg": frozenset("nivwxlcoqHsSUFP"), "grep": frozenset("nivwxlLcoqshHrREFP")}
SEARCH_LONG = {
    "rg": frozenset(("line-number ignore-case case-sensitive smart-case invert-match word-regexp line-regexp "
                     "files-with-matches count only-matching quiet with-filename no-heading hidden fixed-strings "
                     "pcre2 multiline").split()),
    "grep": frozenset(("line-number ignore-case invert-match word-regexp line-regexp files-with-matches "
                       "files-without-match count only-matching quiet no-messages no-filename with-filename "
                       "recursive extended-regexp fixed-strings perl-regexp").split()),
}
SEARCH_VALUES = {"e": "pattern", "regexp": "pattern", "f": "file", "file": "file",
                 "A": "number", "after-context": "number", "B": "number", "before-context": "number",
                 "C": "number", "context": "number", "m": "number", "max-count": "number"}
PS_SEARCH_FLAGS = frozenset("simplematch casesensitive allmatches list quiet noemphasis notmatch".split())
PS_SEARCH_VALUES = {"pattern": "pattern", "path": "file", "literalpath": "file",
                    "context": "number", "encoding": "encoding"}
SEARCH_ENCODINGS = frozenset(("ascii bigendianunicode unicode utf7 utf8 utf8bom utf8nobom utf32 default oem").split())


def _search_words(command, msys):
    """Literal search words and plain pipe separators, with offsets in the original command."""
    quote, i, splits, pipes = None, 0, set(), []
    while i < len(command):
        char = command[i]
        nxt = command[i + 1:i + 2]
        if char in "\r\n\0":
            raise Unsupported("search command has another line or NUL")
        if quote == "'":
            if char == "'":
                if not msys and nxt == "'":
                    i += 1
                else:
                    quote = None
        elif quote == '"':
            if char in "$`":
                raise Unsupported("search command expands a quoted word")
            if char == '"':
                if not msys and nxt == '"':
                    i += 1
                else:
                    quote = None
            elif msys and char == "\\" and nxt in ('"', "\\"):
                i += 1
        elif char in "'\"":
            quote = char
        elif char == "|":
            pipes.append(i)
        elif char in ";&<>`(){}$%!#" or (msys and char == "\\"):
            raise Unsupported("search command has shell syntax")
        elif char.isspace():
            splits.add(i)
        i += 1
    if quote:
        raise Unsupported("search command has an unterminated quote")
    out, base = [], 0
    for end in [*pipes, len(command)]:
        stage, pos = [], base
        for group in _glued_words(command[base:end]):
            raw = "".join(group)
            start = command.find(raw, pos, end)
            if stage and not any(index in splits for index in range(pos, start)):
                first = stage[-1][1]
                stage[-1] = (command[first:start + len(raw)], first, start + len(raw))
            else:
                stage.append((raw, start, start + len(raw)))
            pos = start + len(raw)
        if not stage and pipes:
            raise Unsupported("search pipeline has an empty stage")
        out.extend(stage)
        if end < len(command):
            out.append(("|", end, end + 1))
        base = end + 1
    return out


def _search_scalar(raw, msys):
    """One nonempty literal scalar, never concatenated quote fragments or an array/splat."""
    if not raw:
        raise Unsupported("search flag is missing a value")
    if raw[0] in "'\"":
        quote = raw[0]
        if raw[-1] != quote:
            raise Unsupported("search value joins quoted and bare fragments")
        inner = raw[1:-1]
        if msys:
            inner = re.sub(r"\\[\"\\]", "", inner) if quote == '"' else inner
        else:
            inner = inner.replace(quote * 2, "")
        if quote in inner:
            raise Unsupported("search value joins quote fragments")
    elif any(char in raw for char in "'\",") or raw.startswith("@"):
        raise Unsupported("search value is a join, array or splat")
    value = _dequote(raw, msys)
    if not value:
        raise Unsupported("search value is empty")
    return value


def _search_pattern(raw, msys):
    value = _search_scalar(raw, msys)
    if raw[0] not in "'\"" and GLOB_CHARS.search(raw):
        raise Unsupported("bare search pattern may expand")
    return value


def _search_option(raw, verb):
    """(arity, value offset) of an exact supported flag; None means an ordinary positional word."""
    if not raw.startswith("-") or raw == "-":
        return None
    if verb == "select-string":
        name, sep, _ = raw[1:].partition(":")
        name = name.lower()
        if sep and raw.endswith(":"):
            raise Unsupported("search flag has an empty glued value")
        if name in PS_SEARCH_FLAGS and not sep:
            return "flag", len(raw)
        if name in PS_SEARCH_VALUES:
            return PS_SEARCH_VALUES[name], len(name) + 2 if sep else len(raw)
    elif raw.startswith("--"):
        name, sep, _ = raw[2:].partition("=")
        if sep and raw.endswith("="):
            raise Unsupported("search flag has an empty glued value")
        if name in SEARCH_LONG[verb] and not sep:
            return "flag", len(raw)
        if name in SEARCH_VALUES:
            return SEARCH_VALUES[name], len(name) + 3 if sep else len(raw)
    else:
        for i, char in enumerate(raw[1:], 1):
            if char in SEARCH_VALUES:
                return SEARCH_VALUES[char], i + 1
            if char not in SEARCH_SHORT[verb]:
                break
        else:
            return "flag", len(raw)
    raise Unsupported("unknown search flag")


def _search_arguments(words, verb, msys):
    patterns, files, spans, positional = set(), {}, [], []
    explicit, ended, has_targets, i = False, False, False, 1
    while i < len(words):
        raw, start, end = words[i]
        if raw == "--" and verb != "select-string" and not ended:
            ended, i = True, i + 1
            continue
        if not ended and raw[0] in "'\"" and _dequote(raw, msys).startswith("-"):
            raise Unsupported("search option is not bare")
        option = None if ended else _search_option(raw, verb)
        if option is None:
            _search_scalar(raw, msys)
            positional.append(i)
            i += 1
            continue
        if positional and verb != "select-string":
            raise Unsupported("native search option follows an operand")
        kind, offset = option
        if kind == "flag":
            i += 1
            continue
        if offset == len(raw):
            i += 1
            if i == len(words):
                raise Unsupported("search flag is missing a value")
            raw, start, end = words[i]
            offset = 0
        value_raw = raw[offset:]
        value = _search_pattern(value_raw, msys) if kind == "pattern" else _search_scalar(value_raw, msys)
        if kind == "pattern":
            if verb == "select-string" and (patterns or positional or "," in value):
                raise Unsupported("PowerShell pattern is repeated or ambiguous")
            patterns.add(i)
            spans.append((start + offset, end))
            explicit = True
        elif kind == "file":
            files[i] = value
            explicit = explicit or verb != "select-string"
            has_targets = has_targets or verb == "select-string"
        elif kind == "number" and not re.fullmatch(r"[0-9]+", value):
            raise Unsupported("search flag needs a decimal value")
        elif kind == "encoding" and value.lower() not in SEARCH_ENCODINGS:
            raise Unsupported("unknown search encoding")
        i += 1
    if positional and not explicit:
        index = positional.pop(0)
        raw, start, end = words[index]
        _search_pattern(raw, msys)
        patterns.add(index)
        spans.append((start, end))
    if not patterns and not explicit:
        raise Unsupported("search command has no pattern")
    files.update((index, _search_scalar(words[index][0], msys)) for index in positional)
    return spans, patterns, files, has_targets or bool(positional)


def _search_parse(command, msys):
    """Retain one word table only after every stage has passed the bounded search grammar."""
    try:
        words = _search_words(command, msys)
        if not words:
            return None
        verb = words[0][0] if msys else words[0][0].lower()
        if verb not in ("rg", "grep") and not (verb == "select-string" and not msys):
            return None
        pipes = {i for i, (raw, _, _) in enumerate(words) if raw == "|"}
        boundaries = [*sorted(pipes), len(words)]
        start = boundaries[0] + 1
        for end in boundaries[1:]:
            raw = [word[0] for word in words[start:end]]
            if not raw or raw[0] not in ("head", "tail"):
                raise Unsupported("unknown search pipeline filter")
            if not ((len(raw) == 2 and re.fullmatch(r"(?:-[0-9]+|--lines=[0-9]+)", raw[1]))
                    or (len(raw) == 3 and raw[1] == "-n" and re.fullmatch(r"[0-9]+", raw[2]))):
                raise Unsupported("search pipeline filter needs one bare decimal bound")
            start = end + 1
        spans, patterns, files, has_targets = _search_arguments(words[:boundaries[0]], verb, msys)
        return words, spans, patterns, files, pipes, has_targets
    except (ValueError, Unsupported):
        return None


def search_slots(command, msys=False):
    """Pattern spans/indexes and FILE candidates for a bounded search; uncertain chains lift nothing."""
    parsed = _search_parse(command, msys)
    return parsed[1:4] if parsed else ([], set(), {})


def search_scope(command, msys=False):
    """Whether a bounded search parsed and names targets, apart from its pattern-source files."""
    parsed = _search_parse(command, msys)
    return (True, parsed[5]) if parsed else (False, False)


def search_folder_view(command, msys=False):
    """Mask only recognized pattern source spans, preserving original offsets and every neighboring word."""
    spans, _, _ = search_slots(command, msys)
    chars = list(command)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _curl_data(value):
    return bool(value) and not value.startswith("@") and "%output{" not in value


def shell_words(command, msys=False):
    """Every word of a command AS WRITTEN (quotes kept), each with its path candidate (dequoted) or None: the verb has
    none unless it is a redirect (`<path cmd`); a flag's value (`--x=value`, PowerShell's `-Path:value`) and a redirect's
    target glued to its operator (`>path`, `2>>path`, `<path`) are candidates; so is every other argument. A word glued
    from quoted and bare fragments (`"\\\\host"\\share`, `st""ate`) is one word: its raw is the source text, its candidate
    the whole word dequoted by the shell's rules (_dequote; msys is Git Bash). The rules.py callers that take only raw
    words, or lift a hit on a candidate, keep the PowerShell default: a missing or different candidate there leaves the
    original word check standing. Raises ValueError on a command that will not tokenise, Unsupported on a word _dequote
    refuses."""
    return [(raw, cand) for raw, cand, _ in _scan(command, msys)]


def _at_paths(candidate):
    """The paths an `@`-led argument names (oc#294): `-d @file`, `-F f=@file`, `--data=@file`. curl, and other tools, read the
    file after the `@`; joined as written it would be judged at <cwd>/@<path>, which no secret root matches."""
    if not candidate:
        return []
    if candidate.startswith("@"):
        return [candidate[1:]]
    head, at, tail = candidate.partition("=@")
    return [tail] if at and head else []


# A data heredoc (P23-77): one command, `<verb> [args] <<'TAG'`, a QUOTED delimiter (no expansion in the body), the closing TAG
# line last, nothing after it. The verb is a program that reads the body as data or code, never as shell.
HEREDOC = re.compile(r"(?P<head>\S+[^\n<|&;`$()]*)<<[ \t]*(?P<q>['\"])(?P<tag>[A-Za-z_]\w*)(?P=q)[ \t]*\n(?P<body>.*)\n(?P=tag)[ \t]*", re.S)
DATA_HEREDOC_VERBS = frozenset({"python", "python3", "py", "node", "cat", "tee"})


PS_REPLACEMENT = re.compile(r"""
    [ \t]*(?P<p>\$[a-z_][a-z0-9_]*)[ \t]*=[ \t]*'(?P<path>(?:[^'\r\n]|'')+)'[ \t]*\r?\n
    [ \t]*(?P<t>\$[a-z_][a-z0-9_]*)[ \t]*=[ \t]*\[System\.IO\.File\]::ReadAllText\((?P=p)\)[ \t]*\r?\n
    [ \t]*(?P<a>\$[a-z_][a-z0-9_]*)[ \t]*=[ \t]*@'\r?\n
    (?P<body>(?:(?!'@)[^\r\n]*\r?\n)*)'@[ \t]*\r?\n
    [ \t]*(?P<n>\$[a-z_][a-z0-9_]*)[ \t]*=[ \t]*'(?:[^'\r\n]|'')*'[ \t]*\r?\n
    [ \t]*if[ \t]+\((?P=t)\.IndexOf\((?P=n)\)[ \t]+-ne[ \t]+(?P=t)\.LastIndexOf\((?P=n)\)
    [ \t]+-or[ \t]+-not[ \t]+(?P=t)\.Contains\((?P=n)\)\)[ \t]*\{
    [ \t]*throw[ \t]+'(?:[^'\r\n]|'')*'[ \t]*\}[ \t]*\r?\n
    [ \t]*(?P=t)[ \t]*=[ \t]*(?P=t)\.Replace\((?P=n),[ \t]*(?P=a)[ \t]*\+[ \t]*"`n"[ \t]*\+[ \t]*(?P=n)\)[ \t]*\r?\n
    [ \t]*\[System\.IO\.File\]::WriteAllText\((?P=p),[ \t]*(?P=t),[ \t]*
    \[System\.Text\.UTF8Encoding\]::new\(\$false\)\)[ \t]*(?:\r?\n)?
""", re.I | re.X | re.A)


def _replacement_words(command):
    """Recognize only a complete guarded text replacement; a here-string used as a path never qualifies.

    Keep the original word table, changing only wildcard candidates wholly inside the literal replacement body.
    Paths, including the literal file target behind its variable, still reach the ordinary resolved-path judge.
    """
    m = PS_REPLACEMENT.fullmatch(command)
    if (not m or "\r" in command.replace("\r\n", "")
            or ("\r\n" in command and "\n" in command.replace("\r\n", ""))):
        return None
    names = [m[name].lower() for name in ("p", "t", "a", "n")]
    if len(set(names)) != 4 or set(names) & {"$false", "$true", "$null"}:
        return None
    words, out, pos = _scan_words(command), [], 0
    for raw, cand, more in words:
        start = command.find(raw, pos)
        if start < 0 or command[pos:start].strip():
            return None
        pos = start + len(raw)
        if (m.start("body") <= start and pos <= m.end("body")
                and cand and GLOB_CHARS.search(cand) and not re.search(r"[/\\]", cand)):
            out.append((raw, None, []))
        else:
            out.append((raw, cand, more))
    if command[pos:].strip():
        return None
    out.append((m["path"], m["path"].replace("''", "'"), []))
    return out


def _scan(command, msys=False):
    """shell_words' scan. One narrow exemption (P23-77, orch#124): inside the body of a data heredoc (HEREDOC; verb in
    DATA_HEREDOC_VERBS), a word that is exactly `/` or `\\` is code text (`sep = "/"`), not the drive root, so it is not a
    path candidate; without this a python script that merely writes `"/"` resolved to `c:/`, an ancestor of the key roots, and
    was denied. The same for a separator-less word with a wildcard character (_code_text: an f-string's `{type(e).__name__}`
    read as a dotted wildcard and was denied, orch#261). Every other body word is judged as before, so a body that names a key path still denies. Not exempt, and
    judged as today: a shell consumer (`bash <<'EOF'`), an unquoted delimiter, a CR, a stray second delimiter line, anything
    after the closing line, and every direct shell argument (`rg foo /`, `rg foo "/"`). PowerShell relief is confined to
    the complete guarded replacement in _replacement_words; its body paths and lone separators remain judged.
    Named residual: `python - <<'EOF'` whose body walks the root in code (`os.walk('/')`) was never stopped by this fence
    (it sees command words, not what an interpreter does with them) and still is not."""
    replacement = None if msys else _replacement_words(command)
    if replacement is not None:
        return replacement
    m = None if "\r" in command else HEREDOC.fullmatch(command)
    if (not m or verb_of(m["head"].split()[0]) not in DATA_HEREDOC_VERBS
            or any(line.strip() == m["tag"] for line in m["body"].split("\n"))):
        return _scan_words(command, msys)
    # the body is scanned behind a dummy verb word, so its first word is judged like any other
    body = _scan_words("x " + m["body"], msys)[1:]
    return (_scan_words(command[:m.start("body") - 1], msys)
            + [(raw, None if _code_text(cand) else cand, [] if _code_text(cand) else more) for raw, cand, more in body])


def _code_text(cand):
    """A heredoc body word the interpreter reads as code, never as a path: a lone separator, or a word with a wildcard
    character and no separator (`{type(e).__name__}:`, `rows[0].id`). No shell expands a quoted body, and a word with no
    separator can only name something in the cwd, which resolve() already judges. Any separator keeps the word judged."""
    return cand in ("/", "\\") or bool(cand and GLOB_CHARS.search(cand) and not re.search(r"[/\\]", cand))


def _scan_words(command, msys=False):
    """shell_words' scan: (raw, candidate, extra candidates) per word. The extras are additive, never a replacement: the
    stripped path of an `@` argument, and for curl the value glued to a short flag (`-w@x`, `-o/c/x`, `-oC:/x`), which has no
    `=` to split at. A curl data flag's glued value still goes through _curl_data, so `-w%{http_code}` stays data."""
    parsed = _search_parse(command, msys)
    if parsed:
        words, _, patterns, files, pipes, _ = parsed
        raws = [raw for raw, _, _ in words]
    else:
        patterns, files, pipes = set(), {}, set()
        raws = ["".join(g) for g in _glued_words(command)]
    blocks = _scriptblock_words(raws, msys)
    curl = bool(raws) and verb_of(_dequote(raws[0], msys)) == "curl"
    git = bool(raws) and verb_of(_dequote(raws[0], msys)) == "git"
    clock = bool(raws) and verb_of(_dequote(raws[0], msys)) == "date" and all(
        _dequote(r, msys) in ("-u", "--utc") or DATE_FORMAT.fullmatch(_dequote(r, msys)) for r in raws[1:])
    copy = copies(command, msys)                # a copy or move may run: its glued -t<dir> is a path (oc#235)
    out, takes = [], False                      # takes: the previous word was a curl data flag, so this one is its value
    for i, raw in enumerate(raws):
        word = _dequote(raw, msys)
        redirect = REDIRECT.match(word)
        if i in patterns or i in pipes or i in blocks or (i == 0 and not redirect):
            out.append((raw, None, []))
            takes = False
            continue
        w = word[redirect.end():] if redirect else word
        consumed, takes = takes, False          # a value is never a flag: it cannot arm the next word, kept or not
        extra = []
        if curl and consumed and not redirect and _curl_data(w):
            cand = None                         # the one argument a data flag consumes: `--noproxy '*'`, `-w "%{http_code}"`
        elif w.startswith("-"):
            sep = min((j for j in (w.find("="), w.find(":")) if j > 0), default=-1)
            cand = w[sep + 1:] if sep > 0 else None
            if curl and not consumed and w[:sep] in CURL_DATA_FLAGS and _curl_data(cand):
                cand = None                     # the glued form, `--noproxy=*`
            if git and git_format(w):
                cand = None                     # orch#400: `--format=%h%x20%s` is data
            takes = curl and not consumed and w in CURL_DATA_FLAGS
            if curl and not consumed and not w.startswith("--") and len(w) > 2 and not (w[1] == "w" and _curl_data(w[2:])):
                extra += [w[2:], *_at_paths(w[2:])]
            t = -1 if w.startswith("--") else w.find("t", 1)
            if copy and t > 0 and w[t + 1:]:
                extra.append(w[t + 1:])                     # `-troom`, `-ftC:/x`: GNU cp/mv's target directory, glued to the flag
        else:
            cand = None if clock and DATE_FORMAT.fullmatch(w) else w or None      # orch#400: `date -u +%Y-%m-%dT%H:%M:%SZ`
        more = [*extra, *_at_paths(cand)]
        if i in files and files[i] not in (cand, *more):
            more.append(files[i])
        if copy:                                        # an evaluated argument closes on its last operand: `(Copy-Item x room/)`
            more += [c.rstrip(")") for c in (cand, *more) if c and c.endswith(")") and c.rstrip(")")]
        out.append((raw, cand, more))
    return out


# One command, one cwd: no chaining, pipe, redirect, substitution or second line (rules.NOT_SIMPLE is this).
NOT_SIMPLE = re.compile(r"[;&|<>`\r\n]|\$\(")
COPY_VERBS = frozenset({"cp", "mv", "copy", "move", "copy-item", "cpi", "move-item", "mi"})
READERS = frozenset({"rg", "grep", "echo", "select-string", "sls"})            # commands whose arguments are data (oc#235 F2)
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")


def copies(command, msys=False):
    """oc#235: whether a copy or move verb may run in `command`: any word whose dequoted verb is one (`cp`, `c""p`, `c\\p`,
    `Copy-Item`), anywhere, which is main's fence. The one release: a SIMPLE command (no split character) whose first word,
    after `NAME=value` assignments, is a READER, so `rg copy room/` is data. A chain, a group or an unknown first word keeps
    the fence. A parenthesis anywhere voids the release (PowerShell runs `echo ( Copy-Item x room/ )`'s argument), and a verb
    glued to a leading `(` or `@(` still counts. Named costs: `git log --grep move -- room/` and `rg copy "(" room/` still
    count, and a reader that execs (`rg --pre cp`) is released. Raises ValueError as _glued_words does."""
    words = [_dequote("".join(g), msys) for g in _glued_words(command)]
    if not NOT_SIMPLE.search(command) and "(" not in command and ")" not in command:
        first = next((verb_of(w) for w in words if not ASSIGNMENT.match(w)), None)
        if first in READERS:
            return False
    return any(verb_of(w.lstrip("(@")) in COPY_VERBS for w in words)


def verb_of(word):
    """The command a verb word names: its basename, with quotes and a trailing `.exe` dropped, in lower case
    (`"C:/x/Python.EXE"` -> `python`). The one command-name normalizer (oc room:16965). codex.unwrap and
    rules._boot_read move to it at their next edit. It says nothing about WHICH file runs: a caller that needs the
    one on PATH also refuses a word with a directory in it."""
    return re.sub(r"\.exe$", "", os.path.basename(word.strip('"')), flags=re.I).lower()


def shell_tokens(command, msys=False):
    """The path candidates of a command (shell_words' candidates and each word's extras, in order). Raises ValueError as
    shell_words does."""
    return [c for _, cand, extra in _scan(command, msys) for c in (cand, *extra) if c]


# A wildcard's tail is never walked, so a tail segment that is `..` or may match it or a dot-name (`.*`, `.?`, `[.]*`,
# `{.,x}`) could climb out of the directory the wildcard was judged at. Bounded to those spellings: dotglob, globstar,
# GLOBIGNORE and links met while expanding are not modelled (oc#283).
DOTTED = re.compile(r"\.\.$|\.[^/\\]*[*?\[\]{}]|[\[{][^\]}]*\.")
WILD_ANY = re.compile(r"[*?]")                            # the wildcards no Windows file name can hold: always a glob
MSYS_DRIVE = re.compile(r"^/([a-z])(?:/|$)", re.I)       # Git Bash's spelling of a drive: /c/x is C:/x, /c is C:/


def _judge(token, cwd, roots, msys=False, literal=False):
    """(token, resolved, root) for one path candidate. msys: the shell is Git Bash, so `/c/x` reaches C:/x (oc#4); in
    PowerShell it is rooted on the current drive, and stays judged that way. literal: a field its tool opens as written, never
    expands (rules.LITERAL_FIELDS), so `[` `]` `{` `}` are name characters; `*` and `?` stay wildcards (no Windows name holds them)."""
    if msys and token.startswith("~") and token != "~" and not token.startswith(("~/", "~\\")):
        return token, token, "hidden (~user is that user's home in Git Bash, not judged)"
    expanded, unknown = _expand(token)
    if unknown:
        return token, expanded, "unknown variable " + ", ".join(unknown)
    if msys:
        expanded = MSYS_DRIVE.sub(lambda m: m.group(1) + ":/", expanded)
    # Before the glob test: the `?` in `\\?\` is part of a prefix, not a wildcard.
    local = local_form(expanded)
    if local is None:
        return token, expanded, NOT_A_PATH
    expanded = local
    glob = GLOB_CHARS.search(expanded)
    if glob and not (literal and not WILD_ANY.search(expanded)):
        # A wildcard is judged at the directory it expands in: everything before the last separator
        # ahead of the first wildcard character.
        cut = max(expanded.rfind("/", 0, glob.start()), expanded.rfind("\\", 0, glob.start()))
        where = real(os.path.normpath(os.path.join(cwd, expanded[:cut + 1]) if cut >= 0 else cwd))
        root, tail = roots.root_of(where), expanded[cut + 1:]
        if root in IN_TREE and not roots.holds_secret(where) and not any(DOTTED.match(seg) for seg in re.split(r"[\\/]", tail)):
            return token, where + "/" + tail, root
        return token, where + "/" + tail, f"hidden (a wildcard in {root})"
    resolved = real(os.path.normpath(os.path.join(cwd, expanded)))
    return token, resolved, roots.root_of(resolved)


def rooted_without_drive(local):
    """A path rooted with no drive, whose base is therefore the PROCESS's: on Windows `\\x` and `/x` both mean the
    current drive's root. On POSIX `/x` is a complete absolute path (the filesystem root is its base) and `\\x` is not
    rooted at all, so only the backslash form stays refused there."""
    return local[:1] == "\\" or (os.name == "nt" and local[:1] == "/")


def chair_work(token, cwd, chairs=None):
    """The chair whose own `work/` tree this path lies in, or None (oc#37, cxc2 room:10235). Judged TWICE, and both must
    agree: as written (joined to cwd and normalised, no link followed) and as resolved (realpath). A link, junction or
    reparse point that leaves the tree, a wildcard, a variable, a share or a device is never work: it fails closed."""
    if not plain_word(token):
        return None                         # Fable F2, A1, A2: what runs, splits or joins inside it is not the path
    expanded, unknown = _expand(token)
    if unknown:
        return None
    local = local_form(expanded)
    if local is None or GLOB_CHARS.search(local) or DRIVE_RELATIVE.match(local) or rooted_without_drive(local):
        return None                         # Fable F4: `C:x`, or rooted with no drive: the base is the process's
    return _work_owner(os.path.normpath(os.path.join(str(cwd), local)), chairs)


def chair_work_path(path, chairs=None):
    """The chair whose own `work/` tree a STRUCTURED path lies in, or None (oc#45; occ room:16349, cxc2 room:16372, oc
    room:16388): a path from a tool input or a request body, never a shell word, so plain_word's shell-join gate does not
    apply and either Windows separator is taken as given. The same double judgment as chair_work (_work_owner: as written
    and as resolved, both must agree, so a link, junction or reparse point that leaves the tree fails closed). Refused: a
    non-string, empty or NUL-bearing value, a relative, drive-relative or driveless-rooted path, a wildcard, a variable
    or `~`, a share or a device."""
    if not isinstance(path, str) or not path or "\0" in path:
        return None
    local = local_form(path)
    if (local is None or GLOB_CHARS.search(local) or DRIVE_RELATIVE.match(local) or rooted_without_drive(local)
            or not os.path.isabs(local) or VARIABLE.search(local) or local.startswith("~")):
        return None
    return _work_owner(os.path.normpath(local), chairs)


def _work_owner(joined, chairs=None):
    """The ONE core of chair_work and chair_work_path: an absolute, normalised path's owning chair, when it lies in that
    chair's work/ under the chairs root both as written (no link followed) and as resolved (realpath)."""
    root = real(str(chairs or config.CHAIRS_ROOT))

    def owner(p):
        if not inside(p, root) or p == root:
            return None
        chair = p[len(root) + 1:].split("/")[0]
        return chair if inside(p, work_of(root, chair)) else None

    written, resolved = owner(_canon(joined)), owner(real(joined))
    return written if written and written == resolved else None


def _verdict_of(root):
    if root == SECRET:
        return "secret"
    if root.startswith("hidden"):
        return "hidden"
    if root.startswith(("unknown", "unparsed")):
        return "unparsed"
    return "in_tree" if root in IN_TREE else "outside"


# P37-29: a loop over a LITERAL list binds its variable for judgment only. The command that runs is the original bytes; the
# judge reads the loop unrolled, one body per literal, plus every segment outside the loop, and takes the worst verdict. The
# grammar is deliberately narrow and everything else keeps today's answer (the variable stays unknown, the call asks):
#   bash  `for NAME in w1 w2 ...; do BODY; done`            a list of plain words, no quote, expansion or glob
#   pwsh  `foreach ($NAME in 'a','b') { BODY }`              single-quoted plain literals or integers
# Bails (None): a nested or second control word, an eval/read/declare, a here-doc or here-string, a backtick or a comment, an
# unbalanced quote, NAME assigned in the body, a `$NAME` that cannot be replaced whole (`$p.Name`, `${p:-x}`), a list over
# LOOP_MAX. A variable the loop does not bind (`$wt`) stays unknown in its piece, so the call still asks.
LOOP_MAX, LOOP_CAP = 32, 20000
BASH_FOR = re.compile(r"(?<![\w$-])for[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]+in[ \t]+(?P<list>[^;\n]*?)[ \t]*[;\n][ \t\n]*do(?![\w-])", re.S)
PS_FOR = re.compile(r"(?<![\w$-])foreach[ \t]*\([ \t]*\$(?P<name>[A-Za-z_]\w*)[ \t]+in[ \t]+(?P<list>[^()\n;{}$`|&<>]*?)[ \t]*\)[ \t\r\n]*\{", re.I | re.S)
BASH_WORD = re.compile(r"[A-Za-z0-9_.:/@%+=,-]+")
PS_ITEM = re.compile(r"'([A-Za-z0-9_.:/\\@%+=-]+)'|([0-9]+)")
BASH_BAIL = re.compile(r"(?<![\w/.-])(?:for|while|until|case|select|do|eval|read|declare|typeset|local|let|export|getopts|mapfile|readarray|unset)(?![\w-])"
                       r"|printf[ \t]+-v")
# Any way a body can set or run something that sets the bound name: the Variable cmdlets (and `-OutVariable`), their aliases,
# the `variable:` drive, the session-state object, and Invoke-Expression.
PS_BAIL = re.compile(r"(?<![\w-])(?:foreach|for|while|do|switch|sv|si|set|nv|ni|rv|clv|iex|Set-Item|Invoke-Expression)(?![\w-])"
                     r"|-\w*Variable(?![\w-])|variable:|SessionState|PSVariable|\[ref\]", re.I)
DONE = re.compile(r"(?<![\w-])done(?![\w-])")


def _contexts(text, bash):
    """One code per character: c code, d inside double quotes, s inside single quotes, p inside `$( )` or parentheses. None
    when the text cannot be read with confidence: a bash backtick or heredoc, a PowerShell here-string, a comment, an
    unbalanced quote or parenthesis."""
    esc, codes, stack, i, n = "\\" if bash else "`", [], ["c"], 0, len(text)
    while i < n:
        c, top = text[i], stack[-1]
        if top == "s":
            codes.append("s")
            if c == "'":
                if not bash and text[i + 1:i + 2] == "'":
                    codes.append("s"); i += 2; continue          # PowerShell's '' is a quote inside the literal
                stack.pop()
        elif top == "d":
            if c == esc:
                if i + 1 >= n:
                    return None
                codes += ["d", "d"]; i += 2; continue
            if c == '"':
                codes.append("d"); stack.pop()
            elif c == "`":
                return None
            elif text.startswith("$(", i):
                codes += ["p", "p"]; stack.append("p"); i += 2; continue
            else:
                codes.append("d")
        else:
            if c == esc:
                if i + 1 >= n:
                    return None
                codes += [top, top]; i += 2; continue
            if (c == "`" and bash) or (bash and text.startswith("<<", i)) or (not bash and text.startswith(("@'", '@"'), i)):
                return None
            if c == "#" and (i == 0 or text[i - 1] in " \t\r\n;<("):
                return None
            if c in "'\"":
                codes.append("s" if c == "'" else "d"); stack.append("s" if c == "'" else "d")
            elif c == "(":
                codes.append("p"); stack.append("p")
            elif c == ")":
                if top == "c":
                    return None
                codes.append("p"); stack.pop()
            else:
                codes.append(top)
        i += 1
    return codes if stack == ["c"] and len(codes) == n else None


def _bind(body, name, value, bash):
    """`body` with every expansion of the loop variable replaced by `value` outside single quotes, or None when one cannot
    be replaced whole (a suffix, a modifier, an escape in front of it)."""
    codes = _contexts(body, bash)
    if codes is None:
        return None
    loose = re.compile(r"\$\{?" + re.escape(name) + r"(?!\w)", 0 if bash else re.I)
    strict = re.compile(r"\$" + re.escape(name) + (r"(?!\w)" if bash else r"(?![\w.:\[(])") + r"|\$\{" + re.escape(name) + r"\}",
                        0 if bash else re.I)
    out, last = [], 0
    for m in loose.finditer(body):
        if codes[m.start()] == "s":
            continue                                     # single quotes: the text is literal in both shells
        whole = strict.match(body, m.start())
        if not whole or (m.start() and body[m.start() - 1] == ("\\" if bash else "`")):
            return None
        out += [body[last:m.start()], value]
        last = whole.end()
    return "".join(out) + body[last:]


def _loop_pieces(command, bash):
    """The texts to judge in place of `command` when it holds one loop over a literal list (see above): the text before the
    loop, the body once per literal, the text after it. None when the call is not exactly that shape."""
    if not isinstance(command, str) or len(command) > LOOP_CAP:
        return None
    codes = _contexts(command, bash)
    m = (BASH_FOR if bash else PS_FOR).search(command)
    if codes is None or m is None or codes[m.start()] != "c":
        return None
    name = m["name"]
    if bash:
        values = m["list"].split()
        ok = values and all(BASH_WORD.fullmatch(v) for v in values)
        done = next((d for d in DONE.finditer(command, m.end())
                     if codes[d.start()] == "c" and command[:d.start()].rstrip(" \t").endswith((";", "\n"))), None)
        if not ok or done is None:
            return None
        body, post, bail = command[m.end():done.start()], command[done.end():], BASH_BAIL
        assigned = re.compile(r"(?<![\w$-])" + re.escape(name) + r"(?:\[[^\]]*\])?[ \t]*\+?=")
    else:
        items = [PS_ITEM.fullmatch(v.strip()) for v in m["list"].split(",")]
        ok = items and all(items)
        values = [i[1] or i[2] for i in items] if ok else []
        depth, end = 0, None
        for at in range(m.end(), len(command)):
            if codes[at] in "cp" and command[at] in "{}":
                depth += command[at] == "{"
                if command[at] == "}":
                    if depth == 0:
                        end = at
                        break
                    depth -= 1
        if not ok or end is None:
            return None
        body, post, bail = command[m.end():end], command[end + 1:], PS_BAIL
        assigned = re.compile(r"\$\{?" + re.escape(name) + r"\}?[ \t]*(?:[-+*/%]?=(?!=)|\+\+|--)", re.I)
    pre = command[:m.start()].strip()
    if (pre and not pre.endswith((";", "&&", "||")) and not command[:m.start()].rstrip(" \t").endswith("\n")) \
            or not values or len(values) > LOOP_MAX or bail.search(body) or assigned.search(body):
        return None
    pieces = [p for p in (pre.rstrip(";&|").strip(),) if p]
    for value in dict.fromkeys(values):
        text = _bind(body, name, value, bash)
        if text is None or not text.strip() or text.strip()[0] in "<>":
            return None
        pieces.append(text.strip().rstrip(";").strip())
    after = post.lstrip()
    if after[:1] == "|" and after[:2] != "||":
        return None                                      # the loop's output feeds another command (`done | sh`): not judged as pieces
    tail = post.strip().lstrip(";&|").strip()
    if tail[:1] in ("<", ">"):
        return None
    return pieces + ([tail] if tail else [])


# P37-29b: leading `NAME=<absolute literal path>;` statements of a Bash call bind NAME for judgment only (the P37-29 loop trick),
# so `W=C:/x/wt; git -C $W status` is judged as the path written out; the bytes that run are untouched. Only a bare forward-slash
# drive path (`C:/x` or `/c/x`) with no quote, `$`, glob, `;`, space or backslash binds; at most ASSIGN_MAX statements, a name
# once. Anything else (a reassignment, export, a loop or eval anywhere, `${W:-x}`, `$W.txt`) returns None: the variable stays
# unknown and the call asks, as before. Each VALUE is also judged as a path of its own, used or not.
ASSIGN_MAX = 8
# The value is a bare absolute path in this platform's spelling: a drive path (or Git Bash's /c/x) on Windows;
# on POSIX a leading-slash path, and a drive spelling still binds because the fixture may be Windows text.
ASSIGN_VALUE = (r"(?:[A-Za-z]:|/[A-Za-z])/[A-Za-z0-9_.@+,-][A-Za-z0-9_./@+,-]*" if os.name == "nt"
                else r"(?:[A-Za-z]:)?/[A-Za-z0-9_.@+,-][A-Za-z0-9_./@+,-]*")
ASSIGN_HEAD = re.compile(r"[ \t]*(?P<name>[A-Za-z_]\w*)=(?P<value>" + ASSIGN_VALUE + r")[ \t]*(?:;|\n)")
ASSIGN_BAIL = re.compile(r"(?<![\w/.-])(?:while|until|case|select|eval|read|declare|typeset|local|let|export|readonly|"
                         r"getopts|mapfile|readarray|unset|source|alias)(?![\w-])|printf[ \t]+-v")
# P29-3: one `for NAME in <literal list>; do ..; done` may follow the assignments, over path OPERANDS only. Any other for/do/done word, in any
# quote context, keeps the bail. A bound name where a command word stands is not judged here: _expanded_command_word (P29-5) asks on the
# original text before any unrolling.
LOOP_WORD = re.compile(r"(?<![\w$-])(?:for|do)(?![\w-])")                  # what made the rest loop-shaped before: `done` alone never did
LOOP_WORDS = re.compile(r"(?<![\w$-])(?:for|do|done)(?![\w-])")


def _one_loop_over_operands(rest, bound):
    """Whether `rest` holds exactly one top-level loop, and neither the loop's own name nor a bound one is assigned by its header."""
    codes, loop = _contexts(rest, True), BASH_FOR.search(rest)
    words = [(m[0], codes[m.start()]) for m in LOOP_WORDS.finditer(rest)] if codes else []
    return loop is not None and loop["name"] not in bound and words == [("for", "c"), ("do", "c"), ("done", "c")]


def _assign_pieces(command, bash):
    """The texts to judge in place of `command` when it opens with literal path assignments (see above): each VALUE, then the
    rest with every `$NAME` replaced, a lone loop in it unrolled by _loop_pieces. None when the call is not exactly that shape,
    and a loop that either grammar will not read is None too, never the bound text with its loop left in."""
    if not bash or not isinstance(command, str) or len(command) > LOOP_CAP:
        return None
    bound, at = {}, 0
    while len(bound) < ASSIGN_MAX and (m := ASSIGN_HEAD.match(command, at)):
        if m["name"] in bound:
            return None
        bound[m["name"]], at = m["value"], m.end()
    rest = command[at:].strip()
    if not bound or not rest or ASSIGN_BAIL.search(rest):         # the rest only: a value is path text (`.../Local/...`), never a command word
        return None
    looped = bool(LOOP_WORD.search(rest))
    if looped and not _one_loop_over_operands(rest, bound):
        return None
    for name, value in bound.items():
        if re.search(r"(?<![\w$-])" + re.escape(name) + r"(?:\[[^\]]*\])?[ \t]*\+?=", rest):
            return None                                  # reassigned (or appended to) after the leading statements
        rest = _bind(rest, name, value, True)
        if rest is None:
            return None
    pieces = _loop_pieces(rest, True) if looped else [rest]
    if pieces is None:
        return None
    return [*("echo " + v for v in bound.values()), *pieces]       # an operand, not a command word, so the tokenizer yields it as a path


# P29-5: an expansion where a command word stands. _scan_words skips the first word of every judged text as the verb, so a command word
# spelled with an expansion (`$G commit`, `r$p -rf`, `"$G" x`, `${G:=git} x`, `$(echo git) x`) is neither located nor judged and the raw
# rules never see the verb. resolve() checks the ORIGINAL text, before any loop or assignment unrolling can turn the expansion into a literal.
# Bash: a walk over _contexts words. A statement starts the text, follows `; & | ( newline`, a keyword (do then else elif if while until `!`
# a standalone `{`) or a no-value wrapper (time command builtin nohup); after a value-taking wrapper (env xargs sudo nice timeout stdbuf eval
# exec) every later word that is not an option or a NAME=value counts, as `sudo -u u $p x` hides its command behind an option value. An option
# keeps the slot open (`time -p r$p`) unless it holds an expansion (`env -S"r$p -rf x"`), which asks. Redirections and their targets never
# count. Where _contexts will not read the text (backtick, heredoc, comment, unbalanced quote) a quote-blind scan of the whole text stands
# in; it over-asks inside a heredoc body or a string and clears nothing. PowerShell: the call operator `&` or `.` at a statement start, then
# a word that begins `(` or `$` or holds `$` outside single quotes. Named costs: `"$R" check` and `$HOME/bin/tool` ask, as does a bound
# variable in an env/xargs/sudo/nice/timeout/stdbuf operand and `$((..))` arithmetic whose operand starts with `$`; function definitions
# are not modelled (HOME here, TRIGGER the first function-defined verb seen).
SLOT_EXPANSION = "unparsed (an expansion where a command word stands)"
LEAD_WORDS = ("do", "then", "else", "elif", "if", "while", "until")        # a statement starts after one
PLAIN_WRAPPERS = ("time", "command", "builtin", "nohup")                  # the slot stays open past their options
VALUE_WRAPPERS = ("env", "xargs", "sudo", "nice", "timeout", "stdbuf", "eval", "exec")      # options take values: any later word may be the command
STATEMENT_KEYWORDS = frozenset((*LEAD_WORDS, "!", "{", *PLAIN_WRAPPERS))
ASSIGNED_WORD = re.compile(r"[A-Za-z_]\w*\+?=")
SLOT_LOOSE = re.compile(r"(?:^|[;&|(\n]|(?<![^\s])\{(?=\s)|(?<![\w-])(?:" + "|".join(LEAD_WORDS) + r")(?=\s))[ \t!]*"
                        r"(?:(?:[A-Za-z_]\w*=\S*|!|\d?[<>]+\S*)[ \t]+)*"
                        r"(?:(?<![\w-])(?:" + "|".join((*PLAIN_WRAPPERS, *VALUE_WRAPPERS)) + r")(?=\s)[^;&|()\n]*?[ \t])?"
                        r"(?![A-Za-z_]\w*=)[^\s;&|()]*[$`]")
PS_CALL = re.compile(r"""(?:^|;|\|\|?|&&|\n|\{|\()[ \t]*(?P<op>[&.])[ \t]*(?P<word>"(?:[^"`]|`.)*"?|'[^']*'?|[^\s;|)]+)""")


def _slot_walk(text, codes):
    """The first word of a Bash text that holds an unescaped `$` outside single quotes where a command can start, or None."""
    stack, mode, word, expands, skip = [], "slot", [], False, False
    # mode: slot = the next word is the command; all = after a value-taking wrapper, any later word may be; none = an operand

    def finish():
        nonlocal mode, word, expands, skip
        w, hit, word, expands = "".join(word), expands, [], False
        if not w:
            return None
        if skip:
            skip = False
            return None
        redirect = REDIRECT.match(w)
        if redirect:
            skip = redirect.end() == len(w)               # a bare `>`: the next word is its target
            return None
        if mode == "none" or ASSIGNED_WORD.match(w) or (w.startswith("-") and not hit):
            return None                                       # an option keeps the slot open (`time -p r$p`); an expanding one asks below
        if hit:
            return w
        if mode == "slot":
            verb = verb_of(w)
            mode = "slot" if verb in STATEMENT_KEYWORDS else "all" if verb in VALUE_WRAPPERS else "none"
        return None

    i, n = 0, len(text)
    while i < n:
        c, code = text[i], codes[i]
        if c == "\\" and code != "s":
            word.append(text[i:i + 2])
            i += 2
            continue
        if code in "cp":
            if c == "(":
                stack.append((mode, word, expands, skip))
                mode, word, expands, skip = "slot", [], False, False
                i += 1
                continue
            if c == ")" and stack:
                if (found := finish()) is not None:
                    return found
                mode, word, expands, skip = stack.pop()
                i += 1
                continue
            if c in " \t;|\n" or (c == "&" and text[i - 1:i] not in ("<", ">") and text[i + 1:i + 2] != ">"):
                if (found := finish()) is not None:
                    return found
                if c not in " \t":
                    mode, skip = "slot", False
                i += 1
                continue
        if c == "$" and code != "s":
            expands = True
        word.append(c)
        i += 1
    return finish()


def _expanded_command_word(command, msys):
    """The word that stands where a command is read and holds an expansion, or None. msys: Bash (Git Bash); else PowerShell."""
    if not isinstance(command, str):
        return None
    codes = _contexts(command, msys)
    if msys:
        if codes is None:
            m = SLOT_LOOSE.search(command)
            return m[0].split()[-1] if m else None
        return _slot_walk(command, codes)
    for m in PS_CALL.finditer(command):
        if codes is not None and codes[m.start("op")] in "sd":
            continue
        word = m["word"]
        if word.startswith(("(", "$")) or (word[0] != "'" and "$" in word):
            return word
    return None


def resolve(kind, paths, command, cwd, workspace, roots=None, msys=False, *, powershell_check=True, literal=()):
    """Judge every path a call would reach. `paths` for read and write calls, `command` for shell (msys: Git Bash).
    powershell_check=False preserves candidate extraction for after-the-fact audits; it skips only the punctuation preflight.
    `literal`: the entries of `paths` whose tool opens them as written (see _judge); every other path keeps the glob judgment.
    """
    try:
        roots = roots or Roots(workspace)
    except registry.RegistryError as e:
        return {"verdict": "secret", "judged": [(f"the room registry is unreadable ({e})", None, SECRET)]}
    cwd = str(cwd or workspace or ".")
    judged = []
    if kind == "shell":
        judged.append(("(cwd)", real(cwd), roots.root_of(real(cwd))))   # a relative token rides on it
        try:
            if powershell_check and not msys:
                _dequote(command or "", powershell_check=True)
            if (bad := _expanded_command_word(command, msys)) is not None:      # P29-5: on the original text, before any unrolling
                judged.append((bad, None, SLOT_EXPANSION))
            tokens = []
            for piece in _assign_pieces(command, msys) or _loop_pieces(command, msys) or [command or ""]:   # P37-29/29b: one piece unless a literal loop or leading path assignments
                found = shell_tokens(piece, msys)
                if msys:    # the Bash tool may carry Windows paths: judge the PowerShell reading too (`\\host\x`, `C:\x`), as before
                    found += [t for t in shell_tokens(piece, False) if t not in found]
                tokens += found
        except Unsupported as e:
            judged.append((command, None, f"hidden (unsupported quoting: {e})"))
            tokens = []
        except ValueError as e:
            judged.append((command, None, f"unparsed ({e})"))
            tokens = []
    else:
        tokens = [p for p in paths if isinstance(p, str) and p]
    judged += [_judge(t, cwd, roots, msys and kind == "shell", kind != "shell" and t in literal) for t in tokens]
    verdict = max((_verdict_of(r) for _, _, r in judged), key=RANK.index, default="in_tree")
    return {"verdict": verdict, "judged": judged}


def worst(result):
    """The judged entry that decided the verdict, for a refusal to name."""
    for entry in result["judged"]:
        if _verdict_of(entry[2]) == result["verdict"]:
            return entry
    return None
