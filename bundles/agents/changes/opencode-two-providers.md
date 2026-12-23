bump: patch
opencode: opencode-go/... models run on the OpenCode connection also when other providers (OpenRouter) are connected
beside it; before, a second connection made every opencode-go call "ambiguous provider connections".
