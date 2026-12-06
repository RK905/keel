# keel

GitHub Projects, defined as one YAML file.

`board.yaml` names the project, the repositories, the fields, and the views. keel checks that file before it talks to GitHub, then makes the project match it. Running it again changes nothing.

```sh
pip install .
keel validate
keel plan          # read-only. exit 1 when the project differs
keel apply         # create what is missing and update cards
keel sync --repo OWNER/NAME --number 12
```

Python 3.11 or newer. One dependency, PyYAML. The token is `KEEL_TOKEN`, or the token from `gh auth login`.

## What a run will do

| Line | Meaning |
|---|---|
| `+` | create a project, field, view, or card |
| `~` | set a blank status or area, or mark a closed card done |
| `!` | a person has to do this. keel will not |

Exit 0 when the project matches the file. `plan` exits 1 when it would change something. `apply` exits 1 when a `!` line remains. Exit 2 means a write was sent and the reply never came back: look at the project before running it again.

`apply` stops after `--max-writes` (default 100) and says so. It will not add a card unless it can also set the fields that card needs.

## The file

`board.yaml` in this repository is a complete example. The rules that matter:

- `rules.opened`, `rules.opened_pr`, and `rules.closed` must be options of the status field. When the file leaves them out, keel uses Backlog, In progress, and Done. The example uses Todo, In Progress, and Done, which is the Status field GitHub creates with a new project, so the first apply can set them.
- A repository's `area` is written only when that card's area is blank. `area_rules` match the title or a label, first match wins.
- An open pull request needs `Refs #n` or `Closes #n` (also `Fixes` and `Resolves`, with or without `owner/repo`) in the title or the body. `rules.exempt_authors` skips bots such as dependabot. This check does not block the card; it prints a `!` line.
- `project.number` can be left out the first time. `apply` creates the project and prints the number to add. After that, the number is the identity, not the title.

Colors are `GRAY`, `BLUE`, `GREEN`, `YELLOW`, `ORANGE`, `RED`, `PINK`, and `PURPLE`. Field types are `single_select`, `date`, `text`, `number`, and `iteration`. View layouts are `board`, `table`, and `roadmap`.

Quote any name YAML would otherwise read as a boolean or a number (`No`, `on`, `1.0`). Unknown keys, duplicate keys, anchors, and aliases are refused.

## What keel will not do

An existing single-select field is never rewritten. GitHub's update replaces every option with a new id and clears that field on every card. A missing option is a `!` line: add it in the project settings.

The same refusal covers an iteration field that already exists, a view whose layout or filter already differs, and a status someone has already set on an open card. Closing a card is the exception: a closed issue or pull request is set to `rules.closed`, and the done date is filled when that field is blank.

keel does not route agents, read model bills, mint GitHub App tokens, or edit branch protection. It talks only to `https://api.github.com/graphql`. A query that fails is retried. A mutation is not.

## Action

The default `GITHUB_TOKEN` cannot edit Projects. Pass a fine-grained personal access token, or an installation token from `actions/create-github-app-token`, with Projects write and Issues and pull requests read. Check out the repository first so `board.yaml` is there. Do not run untrusted code in that job before keel.

```yaml
permissions:
  contents: read
jobs:
  board:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: RK905/keel@v0.1.0
        with:
          mode: plan
          token: ${{ secrets.PROJECTS_TOKEN }}
```

`examples/sync.yml` updates one card when an issue or pull request opens, reopens, or closes.

## Limits

One page of 50 fields, 20 views, and 50 field values on a card. Lists of projects, cards, and open issues stop at 500. Past that, keel stops rather than guess. `plan` and `apply` read open issues and pull requests, including pull request bodies, for every repository in the file.

The refusal to rewrite an existing single-select field comes from [Scrum Around and Find Out](https://github.com/ChiefGyk3D/scrum-around-and-find-out).
