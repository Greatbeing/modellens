# CLI

The server doubles as a command-line tool:

```bash
python3 modellens.py --config config.json --data history.json --once probe --limit 20
python3 modellens.py --config config.json --data history.json --once ranking
python3 modellens.py --once recommend --profile fast
```

`--once` accepts the tool arguments as flags: `--limit N`, `--workers N`,
`--contains S`, `--model M`, `--endpoint E`, `--check-tools`, `--no-stream`,
`--profile P`, `--all`. Without `--once` the server speaks MCP over stdio.
