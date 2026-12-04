"""Exact build CLI allowlist. No native Bash/Edit/Write or model-selected config."""
PROFILE='claude-subscription-build-v1'
OPERATION='delegate.start_build'
MCP_CONFIG='{"mcpServers":{"build":{"command":"/opt/executor-tools/stdio-relay","args":[]}}}'
CLI_ARGV=('/opt/claude/claude','--print','--output-format','json','--permission-mode','dontAsk','--tools','',
    '--allowedTools','mcp__build__build_read','mcp__build__build_list','mcp__build__build_write',
    'mcp__build__build_replace','mcp__build__build_delete','mcp__build__build_mkdir','mcp__build__build_test_start','mcp__build__build_test_status',
    '--disallowedTools','Read','Grep','Glob','Bash','Edit','Write','Agent','Task','WebFetch','WebSearch',
    '--strict-mcp-config','--mcp-config',MCP_CONFIG,'--setting-sources','',
    '--settings','{"disableAllHooks":true}','--no-session-persistence','--max-turns','64')
