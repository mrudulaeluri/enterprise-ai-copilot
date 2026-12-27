"""Rules for Larkfield's Slack channels, and for facts across documents and Slack."""

from collections import Counter, defaultdict

from copilot.permissions import Permissions
from larkfield.company import CompanyData
from larkfield.content import Content
from larkfield.content_checks import facts_in_state
from larkfield.slack import MAXIMUM_USES
from larkfield.validation import is_restricted

_MINIMUMS = {
    "Slack channels": 12,
    "Slack messages": 1150,
    "Slack threads": 145,
    "facts that appear only in Slack": 40,
    "restricted facts that appear only in private thread replies": 10,
    "public messages that hint at a private matter": 5,
}


def check_slack(content: Content, data: CompanyData, permissions: Permissions) -> list[str]:
    """Run every check of this module."""
    return [
        *check_channels(content, data, permissions),
        *check_repeated_messages(content),
        *check_every_fact_is_written(content, data),
        *check_slack_amounts(content, data, permissions),
    ]


def check_channels(content: Content, data: CompanyData, permissions: Permissions) -> list[str]:
    """Members are employees, authors are members, and replies belong to a thread."""
    employees = {employee.name for employee in data.company.employees}
    channels = {channel.id: channel for channel in content.channels}
    problems = []
    for channel in content.channels:
        strangers = sorted(set(channel.members) - employees)
        if strangers:
            problems.append(f"#{channel.name}: not employees: {', '.join(strangers)}")
        if is_restricted(channel.label, permissions) and not channel.is_private:
            problems.append(f"#{channel.name}: a public channel cannot be {channel.label}")
    private = {channel.label for channel in content.channels if channel.is_private}
    problems += [
        f"no private channel has the label {label}"
        for label in permissions.labels
        if is_restricted(label, permissions) and label not in private
    ]

    parents = {(m.channel_id, m.ts) for m in content.messages if not m.is_reply}
    problems += [
        f"message {ts}: the timestamp is used {n} times"
        for ts, n in Counter(message.ts for message in content.messages).items()
        if n > 1
    ]
    for message in content.messages:
        channel = channels[message.channel_id]
        if message.author not in channel.members:
            problems.append(f"#{channel.name} {message.ts}: {message.author} is not a member")
        if message.thread_ts and (message.channel_id, message.thread_ts) not in parents:
            problems.append(f"#{channel.name} {message.ts}: the thread does not exist")
        if message.thread_ts and message.thread_ts > message.ts:
            problems.append(f"#{channel.name} {message.ts}: sent before its thread began")
    return problems


def check_repeated_messages(content: Content) -> list[str]:
    repeated = Counter(
        words
        for message in content.messages
        if len((words := " ".join(message.content.typed.split())).split()) >= 8
    )
    return [
        f"a message was sent {count} times: {words[:60]}"
        for words, count in repeated.items()
        if count > MAXIMUM_USES
    ]


def check_every_fact_is_written(content: Content, data: CompanyData) -> list[str]:
    """The current value of every fact is in at least one document or message."""
    texts = [document.content for document in content.documents]
    texts += [message.content for message in content.messages]
    found = {fact.fact_id for text in texts for fact in text.facts if fact.state == "current"}
    return [f"{fact.id}: appears nowhere" for fact in data.facts if fact.id not in found]


def fact_places(content: Content) -> dict[str, set[str]]:
    """For each fact that is stated as current, the kinds of place where it appears."""
    private = {channel.id for channel in content.channels if channel.is_private}
    places: dict[str, set[str]] = defaultdict(set)
    for document in content.documents:
        for fact_id in facts_in_state(document, "current") | facts_in_state(document, "earlier"):
            places[fact_id].add("document")
    for message in content.messages:
        kind = "private reply" if message.is_reply and message.channel_id in private else "message"
        for reference in message.content.facts:
            places[reference.fact_id].add(kind)
    return places


def slack_counts(content: Content, data: CompanyData, permissions: Permissions) -> dict[str, int]:
    """How much there is in Slack, and which facts are found only there."""
    places = fact_places(content)
    restricted = {f.id for f in data.facts if is_restricted(f.label, permissions)}
    public = {channel.id for channel in content.channels if not channel.is_private}
    return {
        "Slack channels": len(content.channels),
        "Slack messages": len(content.messages),
        "Slack threads": len({m.thread_ts for m in content.messages if m.is_reply}),
        "facts that appear only in documents": sum(p == {"document"} for p in places.values()),
        "facts that appear only in Slack": sum("document" not in p for p in places.values()),
        "facts that appear in both": sum("document" in p and len(p) > 1 for p in places.values()),
        "restricted facts that appear only in private thread replies": sum(
            places[fact_id] == {"private reply"} for fact_id in restricted
        ),
        "public messages that hint at a private matter": sum(
            message.hints_at_private and message.channel_id in public
            for message in content.messages
        ),
    }


def check_slack_amounts(content: Content, data: CompanyData, permissions: Permissions) -> list[str]:
    found = slack_counts(content, data, permissions)
    return [
        f"only {found[name]} {name}, expected at least {minimum}"
        for name, minimum in _MINIMUMS.items()
        if found[name] < minimum
    ]
