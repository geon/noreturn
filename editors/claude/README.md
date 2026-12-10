# noreturn language server for Claude Code

A Claude Code plugin that runs `noreturn_lsp.py` for `.noreturn` files. Claude
then gets the compiler's diagnostics after each edit, and can ask for a
symbol's definition, its references, its class on hover, a file's top level
(its classes, fields, methods and values), and where a method is defined
anywhere in the workspace (`Point.translate`, `fromInt`), instead of reading
the checker or grepping. Among the diagnostics are copy hints: each change
that may copy what it changes, and where that value was shared.

## Use

Start Claude Code with the plugin, from the repository root:

```
claude --plugin-dir editors/claude
```

`/plugin` lists it; its Errors tab shows a server that failed to start.

## After changing the language server

The server is started from this checkout, but a running one keeps the
compiler it loaded. After changing `noreturnc.py`, `noreturn_types.py`,
`noreturn_emit.py` or `noreturn_lsp.py`, restart it from Claude Code with:

```
/reload-plugins
```
