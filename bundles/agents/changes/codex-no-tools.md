bump: patch
codex runs calls without tools (text tasks). Its model keeps a fixed tool set, so such a call runs where no tool can
act: a read-only sandbox, no user config.toml (its MCP servers, plugins and model providers are left out), and the
features that run code, reach the network or drive the desktop are off. Every adapter now takes calls without tools:
the "cannot disable all tools" refusal is gone.
