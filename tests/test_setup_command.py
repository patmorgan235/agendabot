"""The logic behind /agenda setup: permission checks and how options merge with current settings."""

from types import SimpleNamespace

import discord

from agendabot.bot import describe, merge_settings, sync_summary
from agendabot.checks import check_setup
from agendabot.store import GuildSettings
from agendabot.sync import SyncResult

ENOUGH = discord.Permissions(
    view_channel=True, send_messages=True, send_messages_in_threads=True, read_message_history=True
)
DART = discord.ForumTag(name="DART")


def role(mentionable=True, default=False):
    return SimpleNamespace(mentionable=mentionable, is_default=lambda: default, mention="<@&42>")


# --- checks -------------------------------------------------------------------------------


def test_minimal_permissions_pass():
    c = check_setup(ENOUGH, [DART], "DART", role())
    assert c.ok and c.warnings == []


def test_missing_permissions_block_setup():
    perms = discord.Permissions(view_channel=True, send_messages=True)
    c = check_setup(perms, [DART], "DART", None)
    assert not c.ok
    assert c.problems == ["I'm missing these permissions in that forum: Send Messages in Threads, Read Message History."]


def test_missing_tag_warns_unless_bot_can_create_it():
    c = check_setup(ENOUGH, [], "DART", None)
    assert c.ok and "no **DART** tag" in c.warnings[0]
    can_create = discord.Permissions(ENOUGH.value | discord.Permissions(manage_channels=True).value)
    assert check_setup(can_create, [], "DART", None).warnings == []


def test_tag_match_ignores_case():
    assert check_setup(ENOUGH, [discord.ForumTag(name="dart")], "DART", None).warnings == []


def test_moderated_tag_blocks_without_manage_threads():
    c = check_setup(ENOUGH, [discord.ForumTag(name="DART", moderated=True)], "DART", None)
    assert not c.ok and "moderator-only" in c.problems[0]


def test_role_checks():
    assert not check_setup(ENOUGH, [DART], "DART", role(default=True)).ok  # @everyone
    c = check_setup(ENOUGH, [DART], "DART", role(mentionable=False))
    assert c.ok and "isn't mentionable" in c.warnings[0]
    can_ping_all = discord.Permissions(ENOUGH.value | discord.Permissions(mention_everyone=True).value)
    assert check_setup(can_ping_all, [DART], "DART", role(mentionable=False)).warnings == []


# --- merging options ----------------------------------------------------------------------


def test_first_setup_uses_defaults():
    s = merge_settings(None, 1, 100, None, False, None, None)
    assert s == GuildSettings(guild_id=1, forum_channel_id=100, mention_role_id=None, include_quorum_notices=False, tag_name="DART")


def test_left_out_options_keep_current_values():
    old = GuildSettings(1, 100, 42, True, "Transit")
    assert merge_settings(old, 1, 200, None, False, None, None) == GuildSettings(1, 200, 42, True, "Transit")


def test_given_options_replace_current_values():
    old = GuildSettings(1, 100, 42, True, "Transit")
    assert merge_settings(old, 1, 100, 7, False, False, "DART") == GuildSettings(1, 100, 7, False, "DART")


def test_remove_role():
    old = GuildSettings(1, 100, 42)
    assert merge_settings(old, 1, 100, None, True, None, None).mention_role_id is None
    assert merge_settings(old, 1, 100, 7, True, None, None).mention_role_id is None  # remove wins


# --- replies ------------------------------------------------------------------------------


def test_describe():
    assert describe(GuildSettings(1, 100, 42, True, "Transit")) == (
        "**Forum:** <#100>\n**Tag:** Transit\n**Pings:** <@&42> when a new meeting day is posted\n**Quorum notices:** posted"
    )
    assert "**Pings:** nobody" in describe(GuildSettings(1, 100))


def test_sync_summary():
    assert sync_summary(SyncResult(created=["1/a", "1/b"], unchanged=["1/c"])) == (
        "Checked dart.org: posted 2 meeting day(s), 1 already up to date."
    )
    assert sync_summary(SyncResult()) == "Checked dart.org: no upcoming meetings listed."
    assert sync_summary(SyncResult(errors=["meetings page: down"])) == "Checked dart.org.\n⚠️ meetings page: down"


def test_is_admin():
    from agendabot.bot import is_admin

    assert is_admin(SimpleNamespace(permissions=discord.Permissions(manage_guild=True)))
    assert not is_admin(SimpleNamespace(permissions=discord.Permissions(send_messages=True)))
