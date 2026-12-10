# Research tool boundary — protocol 2025-06-18

This new package exposes only research_list, research_read and research_search over MCP stdio. Operator startup fixes one retained checkout; tool arguments are relative logical paths and literal search strings. No shell, process creation, networking, environment access, client roots, arbitrary host paths, write tools or provider credentials. The root must be a read-only mount in a separately isolated tool container/UID with no credential/home/socket/host mounts or network. This package is not authentication, OS isolation, task authority or deployment machinery. Root's relay crosses the separate container boundary; never run beside credentials as a same-UID subprocess. Native CLI tools/hooks/plugins must be disabled and independently qualified by backend owner.

Implement official MCP 2025-06-18 subset: JSON-RPC2 newline UTF-8 stdio; initialize/version negotiation; initialized notification; ping; tools/list; tools/call with text content/isError. No subscriptions, sampling, roots, resources, elicitation, HTTP, batches or server-initiated requests. Literal search only, not regex. Bounded frames/session requests/paths/depth/directory visits/file bytes/output/time. Notification cancellation may arrive after this serial bounded request completed and is ignored; operator termination still governs Stop/deadline.

Use descriptor-relative O_NOFOLLOW component traversal from pinned root FD, reject traversal/absolute/hidden components, hardlinks, symlinks, nonregular files and cross-device entries. Check descriptors before and after reading. Filesystem must remain immutable while serving; mount namespace and same-device bind-mount exclusion are operator obligations. Do not infer cross-host/network-filesystem or malicious-kernel protection. Per-request signal timeout supplements bounded work; external operator watchdog remains necessary for kernel-stuck IO and process termination.

Future writable build tools require a separate package/profile/tool names/capabilities/image/qualification, not a research flag or mutation method. Retained artifacts and publisher/failed-work rules stay with existing authorities.

Official primary references verified before implementation:
- https://modelcontextprotocol.io/specification/2025-06-18/basic
- https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle
- https://modelcontextprotocol.io/specification/2025-06-18/basic/transports
- https://modelcontextprotocol.io/specification/2025-06-18/server/tools
- https://modelcontextprotocol.io/specification/2025-06-18/basic/utilities/cancellation

No third-party MCP runtime or dependency installation is required for this deliberately limited protocol. This is not a claim of full MCP feature support or CLI compatibility qualification.
