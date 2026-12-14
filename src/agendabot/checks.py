"""What /agenda setup verifies before saving a server's settings."""

from __future__ import annotations

from dataclasses import dataclass, field

import discord

REQUIRED = {
    "view_channel": "View Channel",
    "send_messages": "Send Messages (Create Posts)",
    "send_messages_in_threads": "Send Messages in Threads",
    "read_message_history": "Read Message History",
}


@dataclass
class SetupCheck:
    problems: list[str] = field(default_factory=list)  # setup is refused
    warnings: list[str] = field(default_factory=list)  # setup goes ahead

    @property
    def ok(self) -> bool:
        return not self.problems


def check_setup(
    perms: discord.Permissions,
    tags: list[discord.ForumTag],
    tag_name: str,
    role: discord.Role | None,
) -> SetupCheck:
    """`perms` are the bot's permissions in the chosen forum channel."""
    result = SetupCheck()
    missing = [label for attr, label in REQUIRED.items() if not getattr(perms, attr)]
    if missing:
        result.problems.append("I'm missing these permissions in that forum: " + ", ".join(missing) + ".")

    tag = next((t for t in tags if t.name.casefold() == tag_name.casefold()), None)
    if tag is None and not perms.manage_channels:
        result.warnings.append(
            f"The forum has no **{tag_name}** tag and I can't create one (needs Manage Channels). "
            "Posts will have no tag until you create it."
        )
    if tag is not None and tag.moderated and not perms.manage_threads:
        result.problems.append(
            f"The **{tag_name}** tag is moderator-only, so I'd need Manage Threads to apply it. "
            "Turn off \"Only allow moderators to apply this tag\" or pick another tag."
        )

    if role is not None:
        if role.is_default():
            result.problems.append("I won't ping @everyone. Pick a specific role.")
        elif not role.mentionable and not perms.mention_everyone:
            result.warnings.append(
                f"{role.mention} isn't mentionable, so my posts won't ping it. Turn on "
                "\"Allow anyone to @mention this role\" in the role's settings."
            )
    return result
