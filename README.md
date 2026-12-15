# docrag

Offline vraagbaak over Linux-documentatie: Debian, Ubuntu, Fedora en Nix/NixOS.

docrag haalt documentatie op (handleidingen, wiki's, manpages en websites die je zelf toevoegt),
maakt daar een lokale zoekindex van en beantwoordt je vragen met een AI-model. Dat model draait
op je eigen Ollama, of desgewenst op Ollama Cloud of een OpenAI-compatibele API. Bij elk antwoord
zie je uit welke documentatie het komt.

![docrag](docs/screenshot.png)

- Eigen app-venster met een wizard voor de eerste start
- Chatgeschiedenis, vastpinnen en filteren per systeem; export en import
- Meerdere computers: de desktop maakt de index, laptops halen die op via een gedeelde map (bijvoorbeeld Nextcloud)
- Documentatie van andere programma's toevoegen via een link; docrag zoekt zelf waar die staat
- Zuinig met videogeheugen: modellen worden vrijgegeven als ze niet nodig zijn

Nodig: [Ollama](https://ollama.com) op deze computer of in je netwerk (of een externe API).

## Installeren

### Debian / Ubuntu / Linux Mint

    wget https://github.com/nozem79/docrag/releases/latest/download/docrag_all.deb
    sudo apt install ./docrag_all.deb

### Fedora

    sudo dnf install https://github.com/nozem79/docrag/releases/latest/download/docrag.noarch.rpm

Bij deb en rpm wordt tijdens de installatie een Python-omgeving gemaakt in /var/lib/docrag/venv.
Daarvoor is één keer internet nodig. Bijwerken naar een nieuwe versie: dezelfde commando's opnieuw.

### NixOS

Eerst proberen, zonder iets te installeren:

    nix run github:nozem79/docrag -- app

Vast installeren met een flake (/etc/nixos/flake.nix):

```nix
{
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";
  inputs.docrag.url = "github:nozem79/docrag";

  outputs = { nixpkgs, docrag, ... }: {
    nixosConfigurations.mijncomputer = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [ ./configuration.nix docrag.nixosModules.default ];
    };
  };
}
```

Of zonder flakes, in configuration.nix:

```nix
imports = [ "${builtins.fetchTarball "https://github.com/nozem79/docrag/archive/main.tar.gz"}/nix/module.nix" ];
```

Daarna in configuration.nix:

```nix
programs.docrag.enable = true;          # docrag met menu-item
programs.docrag.web.enable = true;      # optioneel: webinterface altijd aan
programs.docrag.update.enable = true;   # optioneel, desktop: wekelijks documentatie bijwerken
programs.docrag.pull.enable = true;     # optioneel, laptop: wekelijks de index ophalen
services.ollama.enable = true;          # als Ollama nog niet draait
```

En `sudo nixos-rebuild switch`. Bijwerken naar een nieuwe versie: bij een flake eerst
`nix flake update docrag` in /etc/nixos, daarna opnieuw `sudo nixos-rebuild switch`.

De flake gebruikt zijn eigen nixpkgs-unstable, zodat chromadb dezelfde versie heeft als in het
deb/rpm-pakket. Daardoor kunnen NixOS en Debian/Fedora dezelfde gedeelde index gebruiken.

### Vanuit de broncode

    git clone https://github.com/nozem79/docrag.git
    cd docrag
    ./build.sh        # maakt dist/docrag_<versie>_all.deb en (met rpmbuild) de rpm

## Gebruik

Start docrag via het menu of met `docrag app`. De wizard helpt bij de eerste start:
AI-server kiezen, zoekmodel (bge-m3), systemen, bronnen en de eerste index.

Alles over instellingen, meerdere computers, de terminal en het toevoegen van documentatie
staat in de [handleiding](HANDLEIDING.md).

## Een nieuwe versie uitbrengen

1. Zet het nieuwe versienummer in `VERSION` en in `src/docrag.py` (regel `VERSION = "..."`).
2. Commit en push.
3. Maak een tag en push die:

       git tag v1.6.2
       git push origin v1.6.2

GitHub bouwt dan automatisch het deb- en rpm-pakket, test de Nix-build en zet alles bij
[Releases](https://github.com/nozem79/docrag/releases).

## Licentie

GPL-3.0-or-later. Zie [LICENSE](LICENSE).
