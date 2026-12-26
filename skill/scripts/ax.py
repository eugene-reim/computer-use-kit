#!/usr/bin/env python3
"""AT-SPI accessibility helper for the computer-use skill.

Usage:
  ax.py apps
  ax.py list [--app NAME] [--role ROLE] [--limit N]
  ax.py click TEXT [--app NAME] [--role ROLE] [--index N] [--contains]

Prints concise one-line records. click finds an actionable accessible element
by name (case-insensitive exact first, then substring fallback) and invokes its
click/press/activate/toggle action. Multiple matches are listed for --index N
(0-based) and exit nonzero.
"""
import argparse
import sys
import warnings

from session_env import ensure_session_env

warnings.filterwarnings("ignore", category=DeprecationWarning)

try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
except Exception as e:
    print("ax.py: cannot load AT-SPI (python3-gobject/Atspi): %s" % e,
          file=sys.stderr)
    sys.exit(1)

PREFERRED_ACTIONS = ("click", "press", "activate", "toggle")
PREFERRED_ROLES = {
    "push button", "button", "menu item", "check box", "check menu item",
    "radio button", "radio menu item", "switch", "toggle button", "link",
    "tab", "menu", "combo box",
}
MAX_NODES = 20000
MAX_DEPTH = 30
MAX_CHILDREN = 500


def clean(s):
    return " ".join(str(s or "").replace("\r", " ").replace("\n", " ").split())


def safe_name(acc):
    try:
        return clean(acc.get_name())
    except Exception:
        return ""


def safe_role(acc):
    try:
        return clean(acc.get_role_name())
    except Exception:
        return ""


def safe_actions(acc):
    out = []
    try:
        ai = acc.get_action_iface()
        if ai is None:
            return out
        n = int(ai.get_n_actions())
        for i in range(max(0, min(n, 64))):
            try:
                out.append(clean(ai.get_action_name(i)))
            except Exception:
                out.append("")
    except Exception:
        pass
    return out


def safe_extents(acc):
    try:
        r = acc.get_extents(Atspi.CoordType.SCREEN)
        return (int(r.x), int(r.y), int(r.width), int(r.height))
    except Exception:
        return None


def extents_text(ext):
    if not ext:
        return "-1,-1,0,0"
    return "%d,%d,%d,%d" % ext


def app_matches(app_name, filt):
    if not filt:
        return True
    return filt.casefold() in app_name.casefold()


def role_matches(role, filt):
    if not filt:
        return True
    f = filt.casefold()
    r = role.casefold()
    return f == r or f in r


def get_desktop():
    return Atspi.get_desktop(0)


def iter_apps():
    desktop = get_desktop()
    if desktop is None:
        return
    try:
        n = desktop.get_child_count()
    except Exception:
        return
    for i in range(max(0, min(int(n), 200))):
        try:
            app = desktop.get_child_at_index(i)
        except Exception:
            app = None
        if app is not None:
            yield app, safe_name(app)


def iter_nodes(app_filter=None):
    visited = 0
    for app, app_name in iter_apps():
        if not app_matches(app_name, app_filter):
            continue
        stack = [(app, 0)]
        while stack and visited < MAX_NODES:
            acc, depth = stack.pop()
            visited += 1
            yield app_name, acc, visited
            if depth >= MAX_DEPTH:
                continue
            try:
                n = int(acc.get_child_count())
            except Exception:
                n = 0
            children = []
            for j in range(max(0, min(n, MAX_CHILDREN))):
                try:
                    c = acc.get_child_at_index(j)
                except Exception:
                    c = None
                if c is not None:
                    children.append(c)
            for c in reversed(children):
                stack.append((c, depth + 1))


def preferred_action_index(actions):
    for i, a in enumerate(actions):
        if a.casefold() in PREFERRED_ACTIONS:
            return i, 0
    if actions:
        return 0, 1
    return -1, 2


def cmd_apps(args):
    count = 0
    for app, name in iter_apps():
        print("app=%s" % (name or "?"))
        count += 1
    if count == 0:
        print("no accessible applications")
    return 0


def cmd_list(args):
    shown = 0
    limit = max(1, args.limit)
    truncated = False
    for app_name, acc, _ in iter_nodes(args.app):
        role = safe_role(acc)
        if not role_matches(role, args.role):
            continue
        name = safe_name(acc)
        actions = safe_actions(acc)
        if not name and not actions:
            continue
        ext = safe_extents(acc)
        print("app=%s role=%s name=%s extents=%s actions=%s" % (
            app_name or "?", role or "?", name or "", extents_text(ext),
            ",".join(a for a in actions if a) or "-"))
        shown += 1
        if shown >= limit:
            truncated = True
            break
    print("elements=%d%s" % (shown, " truncated=yes" if truncated else ""))
    return 0


def gather_candidates(text, app_filter, role_filter, contains):
    needle = clean(text).casefold()
    if not needle:
        return []
    exact = []
    partial = []
    seen = set()
    order = 0
    for app_name, acc, _ in iter_nodes(app_filter):
        order += 1
        name = safe_name(acc)
        if not name:
            continue
        role = safe_role(acc)
        if not role_matches(role, role_filter):
            continue
        low = name.casefold()
        is_exact = low == needle
        is_partial = needle in low
        if not contains and not is_exact:
            continue
        if contains and not is_partial:
            continue
        actions = safe_actions(acc)
        if not actions:
            continue
        act_idx, act_pref = preferred_action_index(actions)
        role_pref = 0 if role.casefold() in PREFERRED_ROLES else 1
        ext = safe_extents(acc)
        key = (app_name, role, name, ext, tuple(actions))
        if key in seen:
            continue
        seen.add(key)
        item = {
            "acc": acc, "app": app_name, "role": role, "name": name,
            "actions": actions, "act_idx": act_idx, "ext": ext,
            "match_rank": 0 if is_exact else 1,
            "act_pref": act_pref, "role_pref": role_pref, "order": order,
        }
        if contains:
            partial.append(item)
        elif is_exact:
            exact.append(item)
        elif is_partial:
            partial.append(item)
    if contains:
        candidates = partial
    else:
        candidates = exact if exact else partial
    candidates.sort(key=lambda c: (
        c["match_rank"], c["act_pref"], c["role_pref"], c["order"]))
    preferred = [c for c in candidates if c["act_pref"] == 0]
    if preferred:
        candidates = preferred
    return candidates


def describe(item, idx=None):
    prefix = "[%d] " % idx if idx is not None else ""
    return "%sapp=%s role=%s name=%s extents=%s actions=%s" % (
        prefix, item["app"] or "?", item["role"] or "?", item["name"],
        extents_text(item["ext"]),
        ",".join(a for a in item["actions"] if a) or "-")


def cmd_click(args):
    candidates = gather_candidates(
        args.text, args.app, args.role, args.contains)
    if not candidates:
        print("ax.py: no actionable element matching name=%r app=%r role=%r"
              % (args.text, args.app, args.role), file=sys.stderr)
        return 1
    if args.index is not None:
        idx = args.index
        if idx < 0 or idx >= len(candidates):
            print("ax.py: --index %d out of range (0..%d)"
                  % (idx, len(candidates) - 1), file=sys.stderr)
            return 1
        chosen = candidates[idx]
    elif len(candidates) > 1:
        for i, item in enumerate(candidates):
            print(describe(item, i))
        print("ax.py: multiple actionable matches; use --index N (0-based)",
              file=sys.stderr)
        return 2
    else:
        chosen = candidates[0]
    acc = chosen["acc"]
    act_idx = chosen["act_idx"]
    try:
        ai = acc.get_action_iface()
        if ai is None:
            raise RuntimeError("no action interface")
        res = ai.do_action(act_idx)
        if res is False:
            raise RuntimeError("do_action returned false")
    except Exception as e:
        print("ax.py: action failed for app=%s role=%s name=%s: %s"
              % (chosen["app"], chosen["role"], chosen["name"], e),
              file=sys.stderr)
        return 1
    print("clicked app=%s role=%s name=%s extents=%s" % (
        chosen["app"] or "?", chosen["role"] or "?", chosen["name"],
        extents_text(chosen["ext"])))
    return 0


def main():
    ensure_session_env()
    ap = argparse.ArgumentParser(
        description="AT-SPI accessibility helper for the computer-use skill.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("apps")
    p.set_defaults(func=cmd_apps)

    p = sub.add_parser("list")
    p.add_argument("--app", default=None)
    p.add_argument("--role", default=None)
    p.add_argument("--limit", type=int, default=80)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("click")
    p.add_argument("text")
    p.add_argument("--app", default=None)
    p.add_argument("--role", default=None)
    p.add_argument("--index", type=int, default=None)
    p.add_argument("--contains", action="store_true")
    p.set_defaults(func=cmd_click)

    args = ap.parse_args()
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        print("ax.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
