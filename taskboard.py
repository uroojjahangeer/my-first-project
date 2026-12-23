#!/usr/bin/env python3
"""Taskboard: a command line interpreter for your to-do list.

Run with no arguments for the interactive prompt, or pass one command:
    python3 taskboard.py
    python3 taskboard.py list today

Tasks are saved to ~/.taskboard.json (override with TASKBOARD_FILE).
Needs Python 3.8+ and nothing else.
"""
import cmd
import json
import os
import shutil
import sys
import textwrap
import time
import unicodedata
from datetime import date, timedelta

DATA_FILE = os.environ.get("TASKBOARD_FILE") or os.path.expanduser("~/.taskboard.json")

PRI_NAMES = {1: "High", 2: "Medium", 3: "Low"}
PRI_WORDS = {"1": 1, "high": 1, "h": 1, "2": 2, "medium": 2, "med": 2, "m": 2,
             "3": 3, "low": 3, "l": 3}
STATUSES = {"todo": "To do", "doing": "Doing", "done": "Done"}
FILTERS = ("all", "today", "upcoming", "done")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

HELP = """
  add <title> [!pri] [@due] [#tag]   add a task
  list [all|today|upcoming|done] [search words]
  find <words>                       search titles and tags
  board [search words]               To do / Doing / Done columns
  done <n> [n...]                    mark finished
  undo <n> [n...]                    move back to To do
  move <n> todo|doing|done           change column
  start <n>                          same as: move <n> doing
  edit <n> [new title] [!pri] [@due] [#tag]
  rm <n> [n...]                      delete
  stats                              completion and last 7 days
  import <file.json>                 add tasks saved by the web version
  help                               show this
  quit                               leave

  !pri  !high !medium !low  (or !1 !2 !3)
  @due  @today @tomorrow @fri @+3 @2027-01-15 @none
  #tag  #work              (#none clears it)
  Put a backslash first to keep a symbol in the title: \\#42
"""

USE_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ
if USE_COLOR and os.name == "nt":
    os.system("")  # enables ANSI codes in the Windows console


def paint(text, code):
    return "\033[%sm%s\033[0m" % (code, text) if USE_COLOR else text


class TaskError(Exception):
    pass


def clean(text):
    """Drop control characters so stored text cannot drive the terminal."""
    return "".join(c for c in str(text) if unicodedata.category(c)[0] != "C")


# ---------- dates ----------

def parse_date(word):
    word = word.lower()
    today = date.today()
    if word in ("none", ""):
        return ""
    if word == "today":
        return today.isoformat()
    if word == "tomorrow":
        return (today + timedelta(1)).isoformat()
    if word[:3] in WEEKDAYS and word.isalpha():
        ahead = (WEEKDAYS.index(word[:3]) - today.weekday()) % 7 or 7
        return (today + timedelta(ahead)).isoformat()
    try:
        if word.startswith("+"):
            return (today + timedelta(int(word[1:]))).isoformat()
        return date.fromisoformat(word).isoformat()
    except (ValueError, OverflowError):
        raise TaskError("Unknown date '%s'. Try today, fri, +3 or 2027-01-15." % word)


def format_due(value):
    due = date.fromisoformat(value)
    diff = (due - date.today()).days
    if diff in (-1, 0, 1):
        return {-1: "Yesterday", 0: "Today", 1: "Tomorrow"}[diff]
    text = "%s %d" % (due.strftime("%b"), due.day)
    return text if due.year == date.today().year else "%s %d" % (text, due.year)


def parse_fields(text):
    """Split 'Title !high @fri #work' into a dict of the parts present."""
    fields, title = {}, []
    for word in text.split():
        mark, rest = word[0], word[1:]
        if mark == "\\" and rest[:1] in ("!", "@", "#"):
            title.append(rest)
        elif mark == "!" and rest.lower() in PRI_WORDS:
            fields["pri"] = PRI_WORDS[rest.lower()]
        elif mark == "@" and rest:
            fields["due"] = parse_date(rest)
        elif mark == "#" and rest:
            fields["tag"] = "" if rest.lower() == "none" else clean(rest)[:20]
        else:
            title.append(word)
    if title:
        fields["title"] = clean(" ".join(title))[:200]
    return fields


# ---------- storage ----------

def normalise(raw):
    """Turn one stored record into a complete, safe task."""
    if not isinstance(raw, dict) or not clean(raw.get("title", "")).strip():
        raise TaskError("A task has no title.")
    try:
        due = date.fromisoformat(raw["due"]).isoformat() if raw.get("due") else ""
        pri = int(raw.get("pri", 2))
        done_at = float(raw["doneAt"]) if raw.get("doneAt") else None
        if done_at:
            date.fromtimestamp(done_at / 1000)
        number = int(raw.get("n") or 0)
    except (TypeError, ValueError, OverflowError, OSError):
        raise TaskError("A task has an unreadable date or number.")
    status = raw.get("status")
    return {"n": number,
            "id": str(raw.get("id") or "%x" % time.time_ns()),
            "title": clean(raw["title"])[:200],
            "pri": pri if pri in PRI_NAMES else 2,
            "due": due,
            "tag": clean(raw.get("tag") or "")[:20],
            "status": status if status in STATUSES else "todo",
            "doneAt": done_at}


def read_tasks(path):
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    if isinstance(data, str):  # a localStorage value that was quoted twice
        data = json.loads(data)
    if not isinstance(data, list):
        raise TaskError("Expected a list of tasks.")
    return [normalise(item) for item in data]


def number_tasks(tasks):
    """Give every task a unique, stable number to type."""
    used = set()
    top = max((t["n"] for t in tasks), default=0)
    for t in tasks:
        if t["n"] <= 0 or t["n"] in used:
            top += 1
            t["n"] = top
        used.add(t["n"])


def save(tasks):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(tasks, f, indent=2)
    os.replace(tmp, DATA_FILE)


def sample_tasks():
    today = date.today()
    rows = [("Plan the week", 1, today.isoformat(), "work", "doing"),
            ("Book dentist appointment", 2, (today + timedelta(1)).isoformat(), "health", "todo"),
            ("Try: move 3 doing, then board", 3, "", "tip", "todo")]
    return [normalise({"n": i, "id": "seed%d" % i, "title": a, "pri": b, "due": c,
                       "tag": d, "status": e})
            for i, (a, b, c, d, e) in enumerate(rows, 1)]


def load():
    if not os.path.exists(DATA_FILE):
        tasks = sample_tasks()
        save(tasks)
        return tasks
    tasks = read_tasks(DATA_FILE)
    number_tasks(tasks)
    return tasks


# ---------- display ----------

def visible(tasks, which="all", query=""):
    today = date.today().isoformat()
    query = query.lower()

    def keep(t):
        if query and query not in (t["title"] + " " + t["tag"]).lower():
            return False
        done = t["status"] == "done"
        if which == "today":
            return not done and t["due"] == today
        if which == "upcoming":
            return not done and t["due"] > today
        if which == "done":
            return done
        return True

    return sorted(filter(keep, tasks),
                  key=lambda t: (t["status"] == "done", t["due"] or "9999", t["pri"]))


def is_overdue(t):
    return bool(t["due"]) and t["due"] < date.today().isoformat() and t["status"] != "done"


def meta(t):
    parts = [PRI_NAMES[t["pri"]]]
    if t["due"]:
        parts.append(("Overdue: " if is_overdue(t) else "") + format_due(t["due"]))
    if t["tag"]:
        parts.append("#" + t["tag"])
    return " · ".join(parts)


def show_task(t):
    mark = {"todo": "[ ]", "doing": "[~", "done": "[x]"}[t["status"]]
    color = {1: "31", 2: "33", 3: "32"}[t["pri"]]
    title = paint(t["title"], "9;2") if t["status"] == "done" else paint(t["title"], "1")
    info = paint(meta(t), "31" if is_overdue(t) else "2")
    print("%s %3d %s %s\n        %s" % (paint("▌", color), t["n"], mark, title, info))


def width_of(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else
               0 if unicodedata.combining(c) else 1 for c in text)


def wrap_cells(text, width):
    """Wrap to a column width, allowing for double-width characters."""
    lines = []
    for line in textwrap.wrap(text, width) or [""]:
        current = ""
        for char in line:
            if width_of(current + char) > width:
                lines.append(current)
                current = ""
            current += char
        lines.append(current)
    return lines


def show_board(tasks, query=""):
    items = visible(tasks, "all", query)
    total = shutil.get_terminal_size((90, 24)).columns
    width = (total - 6) // 3
    stacked = width < 22
    if stacked:
        width = max(total - 1, 20)
    columns = []
    for key, name in STATUSES.items():
        mine = [t for t in items if t["status"] == key]
        lines = [("%s (%d)" % (name, len(mine)), "1"), ("─" * width, "2")]
        for t in mine:
            lines += [(s, "1") for s in wrap_cells("%d. %s" % (t["n"], t["title"]), width)]
            lines += [(s, "31" if is_overdue(t) else "2") for s in wrap_cells(meta(t), width)]
            lines.append(("", "0"))
        columns.append(lines)
    if stacked:
        for column in columns:
            for text, code in column:
                print(paint(text, code))
        return
    for row in range(max(map(len, columns))):
        cells = []
        for column in columns:
            text, code = column[row] if row < len(column) else ("", "0")
            cells.append(paint(text, code) + " " * (width - width_of(text)))
        print(" │ ".join(cells).rstrip())


def show_stats(tasks):
    done = sum(t["status"] == "done" for t in tasks)
    pct = int(done / len(tasks) * 100 + 0.5) if tasks else 0
    overdue = sum(map(is_overdue, tasks))
    filled = pct * 30 // 100
    print("\n  %s%s %d%%" % (paint("█" * filled, "34"), paint("░" * (30 - filled), "2"), pct))
    print("  %d of %d done · %s\n" % (done, len(tasks),
          "%d overdue" % overdue if overdue else "Nothing overdue"))
    print("  Finished in the last 7 days")
    days = [date.today() - timedelta(i) for i in range(6, -1, -1)]
    counts = [sum(bool(t["doneAt"]) and date.fromtimestamp(t["doneAt" ] / 1000) == d
                  for t in tasks) for d in days]
    peak = max(counts + [1])
    for d, n in zip(days, counts):
        bar = "█" * max(round(n / peak * 30), 1 if n else 0)
        print("  %s %s %s" % (d.strftime("%a"), paint(bar, "34"), n if n else paint("0", "2")))
    print()


# ---------- interpreter ----------

def set_status(t, status):
    if t["status"] == status:
        return
    t["status"] = status
    t["doneAt"] = int(time.time() * 1000) if status == "done" else None


class Shell(cmd.Cmd):
    prompt = "taskboard> "

    def __init__(self):
        super().__init__()
        self.tasks = load()
        self.failed = False

    def onecmd(self, line):
        self.failed = False
        word, _, rest = line.strip().partition(" ")
        line = (word.lower() + " " + rest).strip()
        try:
            return super().onecmd(line)
        except (TaskError, OSError, ValueError) as error:
            self.failed = True
            print("Error: %s" % error)
            return False

    def emptyline(self):
        return False  # do not repeat the last command

    def default(self, line):
        self.failed = True
        print("Unknown command '%s'. Type help." % clean(line.split()[0]))

    def find_task(self, word):
        number = word.lstrip("#")
        for t in self.tasks:
            if number.isdecimal() and t["n"] == int(number):
                return t
        raise TaskError("No task number '%s'. Type list to see them." % clean(word))

    def pick(self, arg):
        words = arg.replace(",", " ").split()
        if not words:
            raise TaskError("Give at least one task number.")
        return [self.find_task(w) for w in words]  # all valid before any change

    def change_status(self, chosen, status):
        for t in chosen:
            set_status(t, status)
        save(self.tasks)
        for t in chosen:
            print("%d → %s: %s" % (t["n"], STATUSES[status], t["title"]))

    def do_add(self, arg):
        fields = parse_fields(arg)
        if "title" not in fields:
            raise TaskError("Usage: add <title> [!pri] [@due] [#tag]")
        task = normalise(fields)
        task["n"] = max((t["n"] for t in self.tasks), default=0) + 1
        self.tasks.append(task)
        save(self.tasks)
        show_task(task)

    def do_list(self, arg):
        words = arg.split()
        which = words.pop(0).lower() if words and words[0].lower() in FILTERS else "all"
        found = visible(self.tasks, which, " ".join(words))
        for t in found:
            show_task(t)
        if not found:
            print("No tasks match this view." if self.tasks else
                  "Your list is empty. Add your first task with: add <title>")

    def do_find(self, arg):
        found = visible(self.tasks, "all", arg.strip())
        for t in found:
            show_task(t)
        if not found:
            print("No tasks match.")

    def do_board(self, arg):
        show_board(self.tasks, arg.strip())

    def do_done(self, arg):
        self.change_status(self.pick(arg), "done")

    def do_undo(self, arg):
        self.change_status(self.pick(arg), "todo")

    def do_start(self, arg):
        self.change_status(self.pick(arg), "doing")

    def do_move(self, arg):
        words = arg.split()
        if len(words) != 2 or words[1].lower() not in STATUSES:
            raise TaskError("Usage: move <n> todo|doing|done")
        self.change_status([self.find_task(words[0])], words[1].lower())

    def do_edit(self, arg):
        number, _, rest = arg.strip().partition(" ")
        task = self.find_task(number)
        fields = parse_fields(rest)
        if not fields:
            raise TaskError("Usage: edit <n> [new title] [!pri] [@due] [#tag]")
        task.update(fields)
        save(self.tasks)
        show_task(task)

    def do_rm(self, arg):
        chosen = self.pick(arg)
        self.tasks = [t for t in self.tasks if t not in chosen]
        save(self.tasks)
        for t in {t["n"]: t for t in chosen}.values():
            print("Deleted %d: %s" % (t["n"], t["title"]))

    def do_stats(self, arg):
        show_stats(self.tasks)

    def do_import(self, arg):
        path = os.path.expanduser(arg.strip().strip("\"'"))
        if not path:
            raise TaskError("Usage: import <file.json>")
        known = {t["id"] for t in self.tasks}
        new = [t for t in read_tasks(path) if t["id"] not in known]
        for t in new:
            t["n"] = 0
        number_tasks(self.tasks + new)
        self.tasks += new
        save(self.tasks)
        print("Imported %d task(s)." % len(new))

    def do_help(self, arg):
        print(HELP)

    def do_quit(self, arg):
        return True

    do_exit = do_quit

    def do_EOF(self, arg):
        print()
        return True


def main():
    try:
        shell = Shell()
    except (TaskError, OSError, ValueError) as error:
        sys.exit("Could not load %s: %s\nThe file was left untouched." % (DATA_FILE, error))
    
    # Filter out IPykernel/Jupyter internal connection and runtime arguments
    args = [a for a in sys.argv[1:] if not a.startswith('-f') and not 'jupyter' in a]
    
    if args:
        shell.onecmd(" ".join(args))
        sys.exit(1 if shell.failed else 0)
    print(paint("Taskboard", "1") + " · " + date.today().strftime("%A, %B %d"))
    print("Type help for commands, quit to leave.")
    while True:
        try:
            shell.cmdloop()
            break
        except KeyboardInterrupt:
            print()
            break


if __name__ == "__main__":
    main()
