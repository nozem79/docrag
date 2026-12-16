# docrag

Offline help desk for Linux documentation: Debian, Ubuntu, Fedora and Nix/NixOS.

docrag fetches documentation (manuals, wikis, manpages and websites you add yourself),
builds a local search index from it and answers your questions with an AI model. That model
runs on your own Ollama, or on Ollama Cloud or an OpenAI-compatible API if you prefer.
Every answer shows which documentation it is based on.

![docrag](docs/screenshot.png)

- Its own app window with a wizard for the first start
- Chat history, pinning and filtering by system; export and import
- Multiple computers: the desktop builds the index, laptops fetch it from a shared folder (for example Nextcloud)
- Add documentation for other programs with a link; docrag finds out where it is
- Careful with video memory: models are unloaded when they are not needed
- Optional internet search via your own SearXNG or Ollama's web search, for questions the manuals do not cover
- English and Dutch (follows your desktop language, or choose in the settings)

Requires: [Ollama](https://ollama.com) on this computer or on your network (or an external API).

Nederlands: zie de [handleiding](HANDLEIDING.md).

## Installation

### Debian / Ubuntu / Linux Mint

    wget https://github.com/nozem79/docrag/releases/latest/download/docrag_all.deb
    sudo apt install ./docrag_all.deb

### Fedora

    sudo dnf install https://github.com/nozem79/docrag/releases/latest/download/docrag.noarch.rpm

With deb and rpm, a Python environment is created in /var/lib/docrag/venv during installation.
This needs internet once. To update to a new version, run the same commands again.

For docrag's own app window you need GTK support for Python (`python3-gi` and
`gir1.2-webkit2-4.1` on Debian/Ubuntu). Without it, `docrag app` opens in your browser instead.

### NixOS

Try it first, without installing anything:

    nix run github:nozem79/docrag -- app

Install permanently with a flake (/etc/nixos/flake.nix):

```nix
{
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";
  inputs.docrag.url = "github:nozem79/docrag";

  outputs = { nixpkgs, docrag, ... }: {
    nixosConfigurations.mycomputer = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [ ./configuration.nix docrag.nixosModules.default ];
    };
  };
}
```

Or without flakes, in configuration.nix:

```nix
imports = [ "${builtins.fetchTarball "https://github.com/nozem79/docrag/archive/main.tar.gz"}/nix/module.nix" ];
```

Then in configuration.nix:

```nix
programs.docrag.enable = true;          # docrag with a menu entry
programs.docrag.web.enable = true;      # optional: web interface always on
programs.docrag.update.enable = true;   # optional, desktop: update the documentation weekly
programs.docrag.pull.enable = true;     # optional, laptop: fetch the index weekly
services.ollama.enable = true;          # if Ollama is not running yet
```

And `sudo nixos-rebuild switch`. To update to a new version: with a flake, first run
`nix flake update docrag` in /etc/nixos, then `sudo nixos-rebuild switch` again.

The flake uses its own nixpkgs-unstable, so chromadb has the same version as in the deb/rpm
package. That way NixOS and Debian/Fedora can use the same shared index.

### From source

    git clone https://github.com/nozem79/docrag.git
    cd docrag
    ./build.sh        # builds dist/docrag_<version>_all.deb and (with rpmbuild) the rpm

## Usage

Start docrag from the menu or with `docrag app`. The wizard helps on the first start:
choose an AI server, the embedding model (bge-m3), systems, sources and the first index.

Everything about settings, multiple computers, the terminal and adding documentation is in
the [manual](MANUAL.md).

## Translations

All texts live in one catalogue, [src/i18n/en.json](src/i18n/en.json): Dutch text on the left,
English on the right. Texts with `{name}` keep their placeholders. To add a language, copy
en.json to for example `de.json`, translate the right-hand side and add the language to
`LANGUAGES` in `src/docrag_i18n.py`.

## Releasing a new version

One command does everything: set the version, commit, tag and push.

    ./release.sh 1.7.1

GitHub then builds the deb and rpm packages, tests the Nix build and puts everything under
[Releases](https://github.com/nozem79/docrag/releases). With the GitHub CLI (`gh`) installed
and logged in, the script waits for the build and tells you when the release is ready.

Other uses:

    ./release.sh                       # release the version that is already in VERSION
    ./release.sh --bundle FILE.bundle  # first take commits and tags from a git bundle

The script stops before pushing if something is off: uncommitted changes, GitHub being ahead
of you, a version mismatch, an existing tag or a broken translation. It asks for confirmation
before it pushes (`--yes` skips that).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
