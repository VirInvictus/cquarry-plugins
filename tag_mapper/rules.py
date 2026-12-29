"""Rule files for tag_mapper: loading, checking, and applying to one value."""

import re
import tomllib
from dataclasses import dataclass

FIELDS = ("tags", "publishers", "series", "authors")
SINGLE_VALUE_FIELDS = ("publishers", "series")
MATCHES = ("exact", "prefix", "regex")
ACTIONS = ("replace", "split", "drop", "add")
# Calibre splits these fields on their separator, so a value cannot contain it.
SEPARATORS = {"tags": ",", "authors": "&"}
_KEYS = {"field", "match", "pattern", "action", "value"}


class RuleError(ValueError):
    """A rule file, or its effect on this library, that cannot be applied."""


def clean(text):
    return re.sub(r"[ \t\r\n\f\v]+", " ", text).strip()


def distinct(values):
    """Drop repeats that differ only in case, as Calibre does; the first wins."""
    kept = {}
    for value in values:
        kept.setdefault(value.lower(), value)
    return list(kept.values())


@dataclass(frozen=True)
class Rule:
    number: int
    field: str
    match: str
    pattern: str
    action: str
    value: str | None = None
    regex: re.Pattern | None = None

    def matches(self, text):
        if self.regex:
            return self.regex.search(text) is not None
        if self.match == "prefix":
            return text[: len(self.pattern)].lower() == self.pattern.lower()
        return text.lower() == self.pattern.lower()

    def outputs(self, text):
        if self.action == "drop":
            return []
        if self.action == "add":
            return [text, self.value]
        if self.action == "split":
            parts = [part for raw in text.split(self.value) if (part := clean(raw))]
            if not parts:
                raise RuleError(f"rule {self.number} leaves nothing of {text!r}")
            return parts
        if self.regex:
            new = self.regex.sub(self.value, text)
        elif self.match == "prefix":
            new = self.value + text[len(self.pattern) :]
        else:
            new = self.value
        if new != text and not (new := clean(new)):
            raise RuleError(
                f'rule {self.number} leaves nothing of {text!r}; use action = "drop"'
            )
        return [new]


def transform(rules, value):
    """Run one value through the rules in order: (results, rules that changed it)."""
    items, used = [value], []
    for rule in rules:
        result = []
        for item in items:
            new = rule.outputs(item) if rule.matches(item) else [item]
            if new != [item] and rule.number not in used:
                used.append(rule.number)
            result.extend(new)
        items = distinct(result)
    return items, used


def settled(rules, value, separator=None):
    """`transform`, refusing a result that a second run would change again."""
    items, used = transform(rules, value)
    if separator:
        for item in items:
            if item != value and separator in item:
                raise RuleError(
                    f"rule {used[-1] if used else '?'} turns {value!r} into {item!r}, "
                    f"which contains {separator!r}"
                )
    for item in items:
        again, more = transform(rules, item)
        if item not in again or not set(again) <= set(items):
            raise RuleError(
                f"{value!r} becomes {item!r}, which rule {more[0]} would change "
                "again on the next run"
            )
    return items, used


def _parse(number, raw):
    def fail(message):
        raise RuleError(f"rule {number}: {message}")

    if not isinstance(raw, dict):
        fail("must be a table")
    if unknown := sorted(set(raw) - _KEYS):
        fail(f"unknown key {', '.join(unknown)}")
    for key, value in raw.items():
        if not isinstance(value, str):
            fail(f"{key} must be a string")
    if missing := [key for key in ("field", "pattern", "action") if not raw.get(key)]:
        fail(f"needs {', '.join(missing)}")
    field = raw["field"].strip().lower()
    match, action = raw.get("match", "exact"), raw["action"]
    pattern, value = raw["pattern"], raw.get("value")
    if field not in FIELDS and not re.fullmatch(r"#\w+", field):
        fail(f"unknown field {raw['field']!r}; use {', '.join(FIELDS)}, or #label")
    if match not in MATCHES:
        fail(f"unknown match {match!r}; use {', '.join(MATCHES)}")
    if action not in ACTIONS:
        fail(f"unknown action {action!r}; use {', '.join(ACTIONS)}")
    if action in ("split", "add") and field in SINGLE_VALUE_FIELDS:
        fail(f"{action} needs a field that holds several values, not {field}")
    if not pattern.strip():
        fail("pattern must not be blank")
    if action == "drop":
        if value is not None:
            fail("drop takes no value")
    elif value is None:
        fail(f"{action} needs a value")
    elif action == "split" and not value:
        fail("split needs the separator as its value")
    elif action == "add" or (action == "replace" and match == "exact"):
        value = clean(value)
        if not value:
            fail("value must not be blank")
    regex = None
    if match == "regex":
        try:
            regex = re.compile(pattern, re.IGNORECASE)
            if action == "replace":
                # Checks the replacement's group references without a match.
                regex.sub(value, "")
        except (re.error, IndexError) as exc:
            fail(f"invalid regular expression or replacement: {exc}")
    return Rule(number, field, match, pattern, action, value, regex)


def _conflicts(rules):
    """Problems visible without a library, for the rules of one field."""
    taken, moves = {}, {}
    for rule in rules:
        if rule.match != "exact" or rule.action == "add":
            continue
        key = rule.pattern.lower()
        if key in taken:
            yield f"rules {taken[key]} and {rule.number} both handle {rule.pattern!r}"
            continue
        taken[key] = rule.number
        if rule.action == "replace" and rule.value.lower() != key:
            moves[key] = (rule.value.lower(), rule.number)
    reported = set()
    for start in moves:
        chain, key = [], start
        while key in moves and key not in chain:
            chain.append(key)
            key = moves[key][0]
        if key == start and start not in reported:
            reported.update(chain)
            numbers = sorted(moves[link][1] for link in chain)
            yield f"rules {', '.join(map(str, numbers))} form a cycle"
    if not reported:
        for rule in rules:
            if rule.match != "regex":
                try:
                    settled(rules, rule.pattern, SEPARATORS.get(rule.field))
                except RuleError as exc:
                    yield str(exc)


def by_field(rules):
    grouped = {}
    for rule in rules:
        grouped.setdefault(rule.field, []).append(rule)
    return grouped


def load(path):
    """The rules of a file and every problem found in it."""
    try:
        with open(path, "rb") as stream:
            data = tomllib.load(stream)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        return [], [f"{path}: {exc}"]
    entries = data.get("rule")
    if set(data) - {"rule"} or not isinstance(entries, list) or not entries:
        return [], [f"{path}: needs [[rule]] tables and nothing else"]
    rules, problems = [], []
    for number, raw in enumerate(entries, 1):
        try:
            rules.append(_parse(number, raw))
        except RuleError as exc:
            problems.append(str(exc))
    if not problems:
        for group in by_field(rules).values():
            problems.extend(dict.fromkeys(_conflicts(group)))
    return rules, problems
