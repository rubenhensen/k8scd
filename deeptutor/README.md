# DeepTutor

[DeepTutor](https://github.com/HKUDS/DeepTutor) at https://tutor.rubenhensen.nl,
behind authentik (admins only, see `httproute.yaml`). Its own login is off:
one user, the admin workspace in `data/user`.

The image runs from source in `/app`; the runtime home is `/app` and its
`data/` is the Longhorn volume. There is no `deeptutor` command, the CLI is
`python -m deeptutor_cli`. Run it as the `deeptutor` user (uid 1000):
`kubectl exec` is root, and root-owned files on the volume break the app.

```bash
kubectl -n deeptutor exec deploy/deeptutor -- runuser -u deeptutor -- sh -c \
  'cd /app && DEEPTUTOR_HOME=/app HOME=/home/deeptutor PYTHONPATH=/app python -m deeptutor_cli doctor --format json'
```

## Providers

- Chat: Anthropic, `claude-sonnet-5-5` (Opus costs about twice as much per token)
- Embedding (knowledge bases): OpenRouter, `openai/text-embedding-3-small`, 1536 dimensions
- Search: DuckDuckGo, no key

The keys live in Vault `kv/deeptutor` (`anthropic_api_key`, `openrouter_api_key`),
reach the namespace through `external-secret.yaml`, and `config apply` copies
them into DeepTutor's settings. The keys travel over stdin, not on a command
line. Run this again after changing a key in Vault:

```bash
kubectl -n deeptutor get secret deeptutor-provider-keys \
  -o go-template='{{.data.anthropic_api_key | base64decode}}{{"\n"}}{{.data.openrouter_api_key | base64decode}}{{"\n"}}' |
kubectl -n deeptutor exec -i deploy/deeptutor -- runuser -u deeptutor -- sh -c '
  read -r ANTHROPIC; read -r OPENROUTER
  cd /app && export DEEPTUTOR_HOME=/app HOME=/home/deeptutor PYTHONPATH=/app
  cat > /tmp/setup.json <<JSON
{
  "llm": {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "DEEPTUTOR_SETUP_LLM_KEY"},
  "embedding": {"provider": "openrouter", "model": "openai/text-embedding-3-small", "dimension": 1536, "api_key_env": "DEEPTUTOR_SETUP_EMBEDDING_KEY"},
  "search": {"provider": "duckduckgo"}
}
JSON
  DEEPTUTOR_SETUP_LLM_KEY="$ANTHROPIC" DEEPTUTOR_SETUP_EMBEDDING_KEY="$OPENROUTER" \
    python -m deeptutor_cli config apply /tmp/setup.json
  rm -f /tmp/setup.json'
kubectl -n deeptutor rollout restart deploy/deeptutor
```

The restart matters: the backend keeps the model settings in memory and
doesn't notice a change made from another process, so without it the app
goes on with the old key.

`sk-ant-oat01-…` tokens (Claude subscriptions, `claude setup-token`) are not
API keys: the API answers 401, and Anthropic's terms keep them to Claude Code
and claude.ai. Use an API key from console.anthropic.com.

Changing the embedding model or its dimension means rebuilding every
knowledge base built with the old one.
