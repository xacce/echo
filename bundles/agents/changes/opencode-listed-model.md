bump: patch
opencode: a model whose provider has no connection of its own (opencode-go/... served by the OpenCode account) is no
longer refused as "model provider unavailable" when opencode itself lists it (`opencode models`) and there is one
connection: that connection serves it. With several connections it stays refused, as ambiguous.
