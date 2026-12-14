// Values come from environment variables so the token never lands in a file or the shell history.
// See infra/README.md.
using 'main.bicep'

param image = readEnvironmentVariable('AGENDABOT_IMAGE')
// Needed on the first deploy. Later, leave DISCORD_TOKEN unset to keep the token in Key Vault.
param discordToken = readEnvironmentVariable('DISCORD_TOKEN', '')
param pollMinutes = int(readEnvironmentVariable('POLL_MINUTES', '120'))
