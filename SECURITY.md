# Security

Report a vulnerability privately through GitHub's security advisories on this repository.

The token is read from `KEEL_TOKEN` or from `gh auth token`. It is sent only to `https://api.github.com/graphql`, it is not written to a log line, and a redirect is refused. A mutation is never retried: if the reply does not arrive, the command exits 2 so the project can be checked before another write.

Do not run untrusted code in the same Actions job before this action. A step that runs earlier in the job can see the token.
