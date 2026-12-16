# docrag - manual

Offline help desk for Linux documentation (Debian, Ubuntu, Fedora, NixOS/Nix).
docrag fetches documentation, builds a local search index from it and answers
questions with an AI model: your own Ollama, Ollama Cloud or an OpenAI-compatible API.

Nederlandse handleiding: [HANDLEIDING.md](HANDLEIDING.md).

## Quick start

1. Install the package (see README.md for all options, including NixOS):

       # Debian / Ubuntu
       wget https://github.com/nozem79/docrag/releases/latest/download/docrag_all.deb
       sudo apt install ./docrag_all.deb

       # Fedora
       sudo dnf install https://github.com/nozem79/docrag/releases/latest/download/docrag.noarch.rpm

   During installation a Python environment is created in /var/lib/docrag/venv and
   chromadb and pywebview are downloaded. This needs internet once. If that failed, or
   docrag stopped working after a major Python upgrade:

       sudo docrag-setup

2. Start docrag from the menu (docrag), or in a terminal with `docrag app`.
   A window of its own opens. On first start a wizard takes you through five steps:

   1. AI servers: which servers give the answers, in order of preference.
      "Test connection" shows whether it works and which models are available.
   2. Embedding model: the model that makes the documentation searchable (bge-m3 by default).
      If it is missing on your Ollama server, you can download it with one button.
   3. Documentation: which systems, and the folder where your chats are stored.
   4. Sources: switch sources on or off, and add documentation for other programs.
   5. Index: fetch and index the documentation. The first time this can take a long time.

   You can change everything later with the Settings button at the bottom left.

   Chat list on the left: choose a system at the top to see only those chats (your choice is remembered).
   The pin next to a chat pins it; pinned chats always stay at the top.
   Pins are synced along with your chats and included in export and import.
   The version number is shown at the bottom left.

   To change a question: hover over it and choose "Edit". Under each answer there is "Regenerate".
   In both cases the messages after that question are removed.

   You can select text in the window and copy it with the right mouse button (this also works
   with screen readers such as VoxFox). Zoom with Ctrl+plus and Ctrl+minus.

On Debian/Ubuntu this is useful too: `sudo apt install debian-handbook debian-reference-en`.

## Language

docrag speaks Dutch and English. By default it follows the language of your desktop
(Dutch for `nl_*`, English otherwise). Change it in Settings, step 1, "Taal / Language".
Your chats and the model's answers are never translated; the model answers in the
language of your question.

## Types of AI server

| Type | Address | Authentication |
|---|---|---|
| Ollama (this computer or your network) | http://localhost:11434 or http://desktop:11434 | none, token, or username + password |
| Ollama Cloud | https://ollama.com | API key from ollama.com/settings/keys |
| OpenAI-compatible | e.g. https://api.openai.com/v1, https://api.groq.com/openai/v1, https://openrouter.ai/api/v1, http://localhost:1234/v1 (LM Studio) | API key |

- Your own Ollama behind a reverse proxy: choose Ollama, enter the https address and
  choose "Token" (Bearer) or "Username and password" (Basic auth) as authentication.
- Thinking: per server choose "Model default", "Off" (faster), "On", or how long the model
  may think (briefly, medium, long). You can open the reasoning under each answer.
  Models that cannot think ignore this setting. With OpenAI-compatible services the service decides.
  Note: some models always think, even with "Off". For example `qwen3:4b`: in Ollama that is the
  thinking-2507 version. For fast answers without thinking use `qwen3:4b-instruct`
  (`ollama pull qwen3:4b-instruct`). docrag still keeps the reasoning of such models separate.
- Answer length: "Short and to the point" (default), "Normal" or "Detailed with explanation".
  Short and to the point means: the solution straight away, only the steps and commands you need,
  no introduction or summary. This applies to all servers. Small models do not always follow it.
- Sources per question (step 1): how many pieces of documentation go with each question (3 to 8, default 6).
  Fewer is faster, especially on a computer without a graphics card.
- Context size (per Ollama server): how much text the model can read per question. Automatic gives
  enough room (8192 to 32768). A fixed, smaller value makes the model use less memory; docrag then
  shortens the text (first fewer sources, then older messages from the conversation).
- docrag uses the first server that is reachable. If it goes away, docrag switches to the
  next one. Each answer shows which model and which server gave it.
- With an external service, your question, the documentation found and the latest messages
  of the chat are sent to that service.
- The embedding model must be the same on all your computers. Ollama Cloud usually offers
  no embedding models; use your own Ollama for that. If you change the embedding model,
  docrag rebuilds the index automatically during the next indexing run.

API keys and passwords are stored in ~/.config/docrag/sources.toml. Only you can read that
file (permissions 600). Settings can only be changed from the computer itself, not over the network.

## Internet search (optional)

For questions the manuals do not cover, such as error messages, new versions or specific hardware.
Off by default; docrag then works completely offline.

Set it up in Settings, Sources step, "Internet search" at the bottom. Choose a search service:
- Your own SearXNG: enter its address, for example http://searxng:8080. SearXNG must be allowed to
  return JSON: in settings.yml under `search:`, add `- json` to `formats:` and restart SearXNG.
- Ollama web search: uses the key of your Ollama Cloud server from step 1, or a key of its own.
  Your question and the pages found then go through ollama.com.

"Test search service" shows right away whether it works.

Usage: tick "Internet" next to the Ask button. If you choose "Also automatically when the documentation
has little to offer", docrag searches the internet by itself when the manuals have nothing that fits.
Only your question goes to the search service. docrag fetches the best pages (3 by default) and uses
them as extra sources, marked "internet"; a click opens the page in your browser. The model is told to
prefer the manuals, because websites are less reliable.

In the terminal: `docrag ask --web "your question"`.

## Video memory

docrag uses two models: the embedding model (bge-m3) and the chat model. By default Ollama keeps
a model in video memory for 5 minutes after use.

- After indexing, docrag unloads the embedding model right away.
- Per Ollama server you choose how long the chat model stays in memory (Settings, step 1):
  default, unload right away, 1 minute, 30 minutes or always.
- "Send questions to another server while indexing" (step 1): if you have a second server
  (for example a smaller model, or Ollama Cloud), questions go there while indexing.
- The Video memory button (bottom left) shows which models are loaded, how much of them is
  on the GPU, and whether they belong to docrag. One click unloads them.
- In the terminal: `docrag memory` and `docrag memory --free`.

## Multiple computers

Indexing only has to happen on one computer. The other computers fetch the index from a
shared folder, for example in Nextcloud.

On the computer that does the indexing (for example your desktop):
1. Settings, step 3 (Documentation), under "This computer": choose "Builds the index itself".
2. Under "Share the index via this folder" enter a folder in Nextcloud, for example ~/Nextcloud/docrag.
3. After each indexing run docrag puts one file there: docrag-index.tar.gz (the index, the
   readable documentation and the list of sources) plus a small docrag-index.json.
   "Share now" in step 5, or `docrag publish`, does it by hand.

On every other computer (laptops):
1. Install docrag and in step 3 of the wizard choose "Fetches the index from a shared folder".
2. Enter the same Nextcloud folder (as it is called on that computer).
3. Done. docrag checks at startup and then every half hour whether there is a newer copy,
   unpacks it and uses it right away, without a restart. "Check and fetch now" in step 5,
   or `docrag sync`, does it by hand.

Good to know:
- The laptop works with its own local copy, so it also works offline.
- docrag checks that the file has been synced completely (with a checksum) before using it.
  A half-synced file is skipped.
- The list of sources comes along. On a laptop you can switch sources on or off, but adding
  and removing them is done on the computer that does the indexing.
- The embedding model must be the same on all computers (it is stored in the copy).
- Use a different folder for the index than for the chats.
- The file can be large (depending on your sources). Nextcloud syncs it again after each
  indexing run.

No Nextcloud? Then choose "Fetches the index via ssh from another computer" and enter the ssh
name of your desktop. `docrag sync` then fetches the index with rsync (`ssh desktop` must work
with an ssh key; close docrag first).

To use your desktop's Ollama from your laptops, let it listen on the network:

    sudo systemctl edit ollama
    # [Service]
    # Environment="OLLAMA_HOST=0.0.0.0:11434"
    sudo systemctl restart ollama

Ollama has no login of its own. Only allow port 11434 from your own network or VPN,
or put it behind a reverse proxy with a token.

## Running in the background (systemd)

Enable as your own user (without sudo):

    # desktop
    systemctl --user enable --now docrag-web.service docrag-update.timer
    # laptop (with a shared folder only docrag-web is needed; it checks every half hour itself)
    systemctl --user enable --now docrag-web.service
    # laptop via ssh
    systemctl --user enable --now docrag-web.service docrag-pull.timer
    # also run when you are not logged in
    loginctl enable-linger $USER

- docrag-web: the web interface at http://127.0.0.1:8484. `docrag app` then only opens
  a window on that server.
- docrag-update.timer (desktop): every Monday night fetch, index and share the documentation.
- docrag-pull.timer (laptop via ssh): every Tuesday afternoon fetch the index from the desktop.

Another time: `systemctl --user edit docrag-update.timer` and under [Timer] put
`OnCalendar=` followed by for example `OnCalendar=Sun 22:00`.

## Terminal

    docrag app                      app window
    docrag serve [--host 0.0.0.0]   web server only (0.0.0.0 = reachable on your network)
    docrag update                   fetch and index documentation
    docrag index --rebuild          rebuild the index from scratch
    docrag publish                  share the index via the shared folder
    docrag sync                     fetch the index (from the shared folder, or via ssh)
    docrag ask --system nixos "how do I write an overlay?"
    docrag ask --web "..."          also search the internet
    docrag ask                      interactive, with follow-up questions
    docrag export-chats [--markdown] [-o file]
    docrag import-chats file.json
    docrag stats                    config, index and which servers are reachable
    docrag init                     create your own config in ~/.config/docrag

The web interface has no login. Only open it with --host 0.0.0.0 on a trusted network
or behind a reverse proxy with authentication.

## Exporting and importing chats

At the bottom left of the app: Export JSON (backup, can also be imported), Export Markdown
(readable files in a zip) and Import. Importing merges with existing chats, so importing
the same file twice does not create duplicate messages.

## Adding documentation for other programs

In the app: Settings, step Sources, "Add source". Paste a link to:
- a program's home page (e.g. https://syncthing.net),
- a documentation site (e.g. https://docs.syncthing.net), or
- a git repository (GitHub, GitLab, Codeberg, your own git server, etc.).

docrag then finds out where the documentation is:
1. links on the page such as "Docs", "Documentation", "Manual" or "Wiki", also to another
   subdomain (docs.program.org) or readthedocs.io;
2. fixed locations such as docs.<domain>, <domain>/docs and wiki.<domain>;
3. llms.txt or sitemap.xml of the documentation site (lists of all pages);
4. "Edit this page" links and git links, to find the source files in the git repository.

You see the candidates found, with the number of pages, examples and a piece of text as
docrag reads it. Choose the right one, optionally say which system it belongs to, and
choose "Add and fetch".

When fetching a website docrag:
- respects robots.txt and fetches no more than about 2 pages per second;
- stays within the folder of the start page, so only that version and that language
  (other languages such as /de/ and /fr/ are skipped);
- fetches at most 2000 pages by default;
- only fetches changed pages again on each update.

docrag cannot read sites that only show their text with JavaScript. It warns you in that
case, and usually offers a git repository as an alternative.

In the terminal:

    docrag add-source https://syncthing.net            # search and choose
    docrag add-source https://syncthing.net --yes      # take the recommended candidate
    docrag add-source https://github.com/syncthing/docs --system ubuntu

Sources that are switched off stay in the index but are skipped when searching.
If you remove a source of your own, its downloaded files and its chunks in the index are deleted too.

## Sources

- NixOS / Nix: nixpkgs manual, NixOS manual, Nix manual, nix.dev
- Ubuntu: Ubuntu OS documentation (github.com/canonical/ubuntu-os-documentation)
- Fedora: Fedora Quick Docs (forge.fedoraproject.org/docs/quick-docs)
- Debian (also for Ubuntu): Debian Handbook and Debian Reference (local packages)
- Optional: the manpages of your own computer

You can also add a source by hand in ~/.config/docrag/sources.toml, for example your notes:

    [[local]]
    name = "notes"
    path = "~/notes"
    systems = ["debian", "nixos"]

## NixOS

See the NixOS section in README.md: install straight from GitHub with a flake
(`github:nozem79/docrag`) or without flakes via `builtins.fetchTarball`.

Note:
- The flake uses its own nixpkgs-unstable. It contains the same chromadb as the deb/rpm
  package, so a shared index works between Debian/Fedora and NixOS. The version without
  flakes uses your system's nixpkgs; on NixOS 25.11 chromadb is older (1.3).
  Better not use that computer as a reader of an index built on Debian.
- On NixOS docrag looks for manpages in /run/current-system/sw/share/man and in your user profile.
- The Debian manuals (debian-handbook, debian-reference) do not exist on NixOS; they are skipped.
- Ollama on NixOS: `services.ollama.enable = true;`

## Uninstalling

    sudo apt purge docrag     # Debian / Ubuntu
    sudo dnf remove docrag    # Fedora

/var/lib/docrag is removed. Your index (~/.local/share/docrag), config (~/.config/docrag)
and chats are kept.
