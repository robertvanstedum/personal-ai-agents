"""Exact retained CLI command; parity-tested against operator engine.py."""
MCP_CONFIG='{"mcpServers":{"research":{"command":"/opt/executor-tools/stdio-relay","args":[]}}}'
CLI_ARGV=('/opt/claude/claude','--print','--output-format','json','--permission-mode','dontAsk','--tools','',
    '--allowedTools','mcp__research__research_read','mcp__research__research_list','mcp__research__research_search',
    '--disallowedTools','Read','Grep','Glob','Bash','Edit','Write','Agent','Task','WebFetch','WebSearch',
    '--strict-mcp-config','--mcp-config',MCP_CONFIG,'--setting-sources','',
    '--settings','{"disableAllHooks":true}','--no-session-persistence','--max-turns','8')
