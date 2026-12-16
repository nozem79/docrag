# docrag - handleiding

Offline vraagbaak over Linux-documentatie (Debian, Ubuntu, Fedora, NixOS/Nix).
docrag haalt documentatie op, maakt er een lokale zoekindex van en beantwoordt
vragen met een AI-model: je eigen Ollama, Ollama Cloud of een OpenAI-compatibele API.

English manual: [MANUAL.md](MANUAL.md).

## Snel starten

1. Installeer het pakket (zie README.md voor alle manieren, ook NixOS):

       # Debian / Ubuntu
       wget https://github.com/nozem79/docrag/releases/latest/download/docrag_all.deb
       sudo apt install ./docrag_all.deb

       # Fedora
       sudo dnf install https://github.com/nozem79/docrag/releases/latest/download/docrag.noarch.rpm

   Tijdens de installatie wordt een Python-omgeving gemaakt in /var/lib/docrag/venv
   en worden chromadb en pywebview gedownload. Daarvoor is één keer internet nodig.
   Lukte dat niet, of werkt docrag niet meer na een grote Python-upgrade:

       sudo docrag-setup

2. Start docrag via het menu (docrag), of in een terminal met `docrag app`.
   Er opent een eigen venster. Bij de eerste start loopt de wizard met je door vijf stappen:

   1. AI-servers: welke servers de antwoorden geven, in volgorde van voorkeur.
      Met "Verbinding testen" zie je of het werkt en welke modellen er zijn.
   2. Zoekmodel: het model dat de documentatie doorzoekbaar maakt (standaard bge-m3).
      Ontbreekt het op je Ollama-server, dan kun je het met één knop downloaden.
   3. Documentatie: over welke systemen, en in welke map je chats komen.
   4. Bronnen: bronnen aan- of uitzetten, en documentatie van andere programma's toevoegen.
   5. Index: documentatie ophalen en indexeren. De eerste keer kan dit lang duren.

   Later wijzig je alles via de knop Instellingen linksonder.

   Chatlijst links: kies bovenaan een systeem om alleen die chats te zien (je keuze wordt onthouden).
   Met het speldje naast een chat pin je hem vast; vastgepinde chats staan altijd bovenaan.
   Vastpinnen gaat mee met de synchronisatie van je chats en met export en import.
   Linksonder staat het versienummer.

   Een vraag aanpassen: ga met de muis over je vraag en kies "Bewerken". Onder elk antwoord staat
   "Opnieuw genereren". In beide gevallen verdwijnen de berichten na die vraag.

   In het venster kun je tekst selecteren en met de rechtermuisknop kopiëren (ook geschikt
   voor voorleessoftware zoals VoxFox). Inzoomen gaat met Ctrl+plus en Ctrl+min.

Op Debian/Ubuntu ook handig: `sudo apt install debian-handbook debian-reference-en`.

## Taal

docrag is er in het Nederlands en het Engels. Standaard volgt docrag de taal van je bureaublad
(Nederlands bij `nl_*`, anders Engels). Wijzigen kan in Instellingen, stap 1, "Taal / Language".
Je chats en de antwoorden van het model worden nooit vertaald; het model antwoordt in de taal
van je vraag.

## Soorten AI-servers

| Soort | Adres | Beveiliging |
|---|---|---|
| Ollama (deze computer of je netwerk) | http://localhost:11434 of http://desktop:11434 | geen, token of gebruikersnaam + wachtwoord |
| Ollama Cloud | https://ollama.com | API-sleutel van ollama.com/settings/keys |
| OpenAI-compatibel | bijv. https://api.openai.com/v1, https://api.groq.com/openai/v1, https://openrouter.ai/api/v1, http://localhost:1234/v1 (LM Studio) | API-sleutel |

- Je eigen Ollama achter een reverse proxy: kies Ollama, vul het https-adres in en
  kies als beveiliging "Token" (Bearer) of "Gebruikersnaam en wachtwoord" (Basic auth).
- Denken (thinking): per server kies je "Standaard van het model", "Uit" (sneller), "Aan", of hoe lang
  het model mag nadenken (kort, gemiddeld, lang). De gedachtegang kun je bij elk antwoord openklikken.
  Modellen die niet kunnen nadenken negeren de instelling. Bij OpenAI-compatibele diensten bepaalt de dienst dit zelf.
  Let op: sommige modellen denken altijd, ook met "Uit". Bijvoorbeeld `qwen3:4b`: dat is in Ollama de
  thinking-2507-versie. Wil je snelle antwoorden zonder nadenken, gebruik dan `qwen3:4b-instruct`
  (`ollama pull qwen3:4b-instruct`). docrag zet de gedachtegang van zulke modellen wel apart.
- Lengte van antwoorden: "Kort en bondig" (standaard), "Normaal" of "Uitgebreid met uitleg".
  Kort en bondig betekent: direct de oplossing, alleen de nodige stappen en commando's, geen
  inleiding of samenvatting. Dit geldt voor alle servers. Kleine modellen houden zich hier niet altijd aan.
- Bronnen per vraag (stap 1): hoeveel stukken documentatie bij elke vraag meegaan (3 tot 8, standaard 6).
  Minder is sneller, vooral op een computer zonder grafische kaart.
- Contextgrootte (per Ollama-server): hoeveel tekst het model per vraag kan lezen. Automatisch kiest docrag
  genoeg ruimte (8192 tot 32768). Met een vaste, kleinere waarde gebruikt het model minder werkgeheugen;
  docrag kort de tekst dan in (eerst minder bronnen, dan oudere berichten uit het gesprek).
- docrag gebruikt de eerste server die bereikbaar is. Valt die weg, dan schakelt docrag
  over naar de volgende. Onder elk antwoord staat welk model en welke server het gaf.
- Bij een externe dienst gaan je vraag, de gevonden stukken documentatie en de laatste
  berichten van de chat naar die dienst.
- Het zoekmodel moet op al je computers hetzelfde zijn. Ollama Cloud biedt meestal
  geen zoekmodellen; gebruik daarvoor een eigen Ollama. Verander je het zoekmodel,
  dan bouwt docrag de index bij de volgende indexering vanzelf opnieuw op.

API-sleutels en wachtwoorden staan in ~/.config/docrag/sources.toml. Dat bestand is
alleen leesbaar voor jou (rechten 600). Instellingen kun je alleen wijzigen vanaf de
computer zelf, niet via het netwerk.

## Zoeken op internet (optioneel)

Voor vragen die niet in de handleidingen staan, zoals foutmeldingen, nieuwe versies of specifieke
hardware. Standaard staat dit uit; docrag werkt dan volledig offline.

Instellen: Instellingen, stap Bronnen, onderaan "Zoeken op internet". Kies een zoekdienst:
- Eigen SearXNG: vul het adres in, bijvoorbeeld http://af4zoek:8080. SearXNG moet resultaten als JSON
  mogen geven: zet in settings.yml onder `search:` bij `formats:` ook `- json`, en herstart SearXNG.
- Zoekfunctie van Ollama: gebruikt de sleutel van je Ollama Cloud-server uit stap 1, of een eigen sleutel.
  Je vraag en de gevonden pagina's gaan dan via ollama.com.

Met "Zoekdienst testen" zie je meteen of het werkt.

Gebruik: vink "Internet" aan naast de knop Vraag. Kies je bij "Wanneer zoeken" voor "Ook vanzelf als de
documentatie weinig oplevert", dan zoekt docrag zelf op internet als de handleidingen niets passends
hebben. Alleen je vraag gaat naar de zoekdienst. docrag haalt de beste pagina's op (standaard 3) en
gebruikt ze als extra bronnen, gemarkeerd met "internet"; een klik opent de pagina in je browser. Het
model krijgt de opdracht de handleidingen voorrang te geven, omdat websites minder betrouwbaar zijn.

In de terminal: `docrag ask --web "je vraag"`.

## Videogeheugen

docrag gebruikt twee modellen: het zoekmodel (bge-m3) en het chatmodel. Ollama houdt een model
standaard 5 minuten na gebruik in het videogeheugen.

- Na het indexeren geeft docrag het zoekmodel direct vrij.
- Per Ollama-server stel je in hoe lang het chatmodel in het geheugen blijft (Instellingen, stap 1):
  standaard, direct vrijgeven, 1 minuut, 30 minuten of altijd.
- "Tijdens het indexeren vragen naar een andere server sturen" (stap 1): heb je een tweede server
  (bijvoorbeeld een kleiner model, of Ollama Cloud), dan gaan vragen tijdens het indexeren daarheen.
- De knop Videogeheugen (linksonder) laat zien welke modellen nu geladen zijn, hoeveel daarvan op de
  GPU staat, en of ze van docrag zijn. Met één klik geef je ze vrij.
- In de terminal: `docrag memory` en `docrag memory --free`.

## Meerdere computers

Indexeren hoeft maar op één computer. De andere computers halen de index uit een gedeelde
map, bijvoorbeeld in Nextcloud.

Op de computer die indexeert (bijvoorbeeld je desktop):
1. Instellingen, stap 3 (Documentatie), bij "Deze computer": kies "Maakt zelf de index".
2. Vul bij "Index delen via deze map" een map in Nextcloud in, bijvoorbeeld ~/Nextcloud/docrag.
3. Na elke indexering zet docrag daar één bestand neer: docrag-index.tar.gz (de index, de
   leesbare documentatie en de lijst met bronnen) plus een klein docrag-index.json.
   Met "Nu delen" in stap 5, of `docrag publish`, kan het ook met de hand.

Op elke andere computer (laptops):
1. Installeer docrag en kies in de wizard bij stap 3 "Haalt de index uit een gedeelde map".
2. Vul dezelfde Nextcloud-map in (zoals die op die computer heet).
3. Klaar. docrag kijkt bij het starten en daarna elk half uur of er een nieuwere kopie is,
   pakt die uit en gebruikt hem meteen, zonder herstart. Met "Nu controleren" in stap 5,
   of `docrag sync`, kan het ook met de hand.

Goed om te weten:
- De laptop werkt met een eigen lokale kopie, dus ook offline.
- docrag controleert of het bestand volledig is gesynchroniseerd (met een controlegetal)
  voordat hij het gebruikt. Een half gesynchroniseerd bestand wordt overgeslagen.
- De lijst met bronnen komt mee. Op een laptop kun je bronnen aan- of uitzetten, maar
  toevoegen en verwijderen doe je op de computer die indexeert.
- Het zoekmodel moet op alle computers hetzelfde zijn (staat in de kopie).
- Gebruik voor de index een andere map dan voor de chats.
- Het bestand kan groot zijn (afhankelijk van je bronnen). Nextcloud synchroniseert het na
  elke indexering opnieuw.

Geen Nextcloud? Kies dan "Haalt de index via ssh van een andere computer" en vul de ssh-naam
van je desktop in. `docrag sync` haalt de index dan met rsync op (`ssh desktop` moet werken
met een ssh-sleutel; sluit docrag eerst).

Wil je de Ollama van je desktop vanaf je laptops gebruiken, laat die dan op het
netwerk luisteren:

    sudo systemctl edit ollama
    # [Service]
    # Environment="OLLAMA_HOST=0.0.0.0:11434"
    sudo systemctl restart ollama

Ollama heeft zelf geen login. Sta poort 11434 alleen toe vanuit je eigen netwerk of VPN,
of zet hem achter een reverse proxy met een token.

## Op de achtergrond laten draaien (systemd)

Zet aan als je eigen gebruiker (zonder sudo):

    # desktop
    systemctl --user enable --now docrag-web.service docrag-update.timer
    # laptop (met gedeelde map is alleen docrag-web nodig; die kijkt zelf elk half uur)
    systemctl --user enable --now docrag-web.service
    # laptop via ssh
    systemctl --user enable --now docrag-web.service docrag-pull.timer
    # ook draaien als je niet bent ingelogd
    loginctl enable-linger $USER

- docrag-web: de webinterface op http://127.0.0.1:8484. `docrag app` opent dan
  alleen een venster op die server.
- docrag-update.timer (desktop): elke maandagnacht documentatie ophalen, indexeren en delen.
- docrag-pull.timer (laptop via ssh): elke dinsdagmiddag de index van de desktop ophalen.

Andere tijd: `systemctl --user edit docrag-update.timer` en zet onder [Timer]
`OnCalendar=` en daarna bijvoorbeeld `OnCalendar=Sun 22:00`.

## Terminal

    docrag app                      app-venster
    docrag serve [--host 0.0.0.0]   alleen de webserver (0.0.0.0 = bereikbaar in je netwerk)
    docrag update                   documentatie ophalen en indexeren
    docrag index --rebuild          index helemaal opnieuw opbouwen
    docrag publish                  index delen via de gedeelde map
    docrag sync                     index ophalen (uit gedeelde map, of via ssh)
    docrag ask --system nixos "hoe maak ik een overlay?"
    docrag ask --web "..."          ook op internet zoeken
    docrag ask                      interactief, met vervolgvragen
    docrag export-chats [--markdown] [-o bestand]
    docrag import-chats bestand.json
    docrag stats                    config, index en welke servers bereikbaar zijn
    docrag init                     eigen config maken in ~/.config/docrag

De webinterface heeft geen login. Zet hem alleen met --host 0.0.0.0 open in een
vertrouwd netwerk of achter een reverse proxy met authenticatie.

## Chats exporteren en importeren

Linksonder in de app: Export JSON (back-up, ook om te importeren), Export Markdown
(leesbare bestanden in een zip) en Importeren. Bij importeren worden bestaande chats
samengevoegd, dus hetzelfde bestand twee keer importeren geeft geen dubbele berichten.

## Documentatie van andere programma's toevoegen

In de app: Instellingen, stap Bronnen, "Bron toevoegen". Plak een link naar:
- de homepage van een programma (bijv. https://syncthing.net),
- een documentatiesite (bijv. https://docs.syncthing.net), of
- een git-repo (GitHub, GitLab, Codeberg, een eigen git-server enz.).

docrag zoekt dan zelf waar de documentatie staat:
1. links op de pagina zoals "Docs", "Documentation", "Manual" of "Wiki", ook naar een ander
   subdomein (docs.programma.org) of readthedocs.io;
2. vaste plekken zoals docs.<domein>, <domein>/docs en wiki.<domein>;
3. llms.txt of sitemap.xml van de documentatiesite (lijsten met alle pagina's);
4. "Edit this page"-links en git-links, om de bronbestanden in de git-repo te vinden.

Je krijgt de gevonden kandidaten te zien, met het aantal pagina's, voorbeelden en een
stukje tekst zoals docrag die leest. Kies de juiste, geef eventueel aan bij welk systeem
die hoort, en kies "Toevoegen en ophalen".

Bij het ophalen van een website:
- houdt docrag zich aan robots.txt en haalt hij niet meer dan ongeveer 2 pagina's per seconde op;
- blijft hij binnen de map van de startpagina, dus alleen die versie en die taal
  (andere talen zoals /de/ en /fr/ worden overgeslagen);
- haalt hij standaard maximaal 2000 pagina's op;
- haalt hij bij elke update alleen gewijzigde pagina's opnieuw op.

Sites die hun tekst alleen met JavaScript tonen, kan docrag niet lezen. docrag waarschuwt
dan, en meestal staat er een git-repo bij als alternatief.

In de terminal:

    docrag add-source https://syncthing.net            # zoeken en kiezen
    docrag add-source https://syncthing.net --yes      # aanbevolen kandidaat nemen
    docrag add-source https://github.com/syncthing/docs --system ubuntu

Uitgezette bronnen blijven in de index, maar worden bij het zoeken overgeslagen.
Verwijder je een eigen bron, dan verdwijnen ook de opgehaalde bestanden en de stukken in de index.

## Bronnen

- NixOS / Nix: nixpkgs-handleiding, NixOS-handleiding, Nix-handleiding, nix.dev
- Ubuntu: Ubuntu OS-documentatie (github.com/canonical/ubuntu-os-documentation)
- Fedora: Fedora Quick Docs (forge.fedoraproject.org/docs/quick-docs)
- Debian (ook voor Ubuntu): Debian Handbook en Debian Reference (lokale pakketten)
- Optioneel: manpages van je eigen computer

Met de hand een bron toevoegen in ~/.config/docrag/sources.toml kan ook, bijvoorbeeld je notities:

    [[local]]
    name = "notities"
    path = "~/notities"
    systems = ["debian", "nixos"]

## NixOS

Zie de sectie NixOS in README.md (Engels): installeren gaat rechtstreeks vanaf GitHub met een flake
(`github:nozem79/docrag`) of zonder flakes via `builtins.fetchTarball`.

Let op:
- De flake gebruikt zijn eigen nixpkgs-unstable. Daarin zit dezelfde chromadb als in het
  deb/rpm-pakket, zodat een gedeelde index tussen Debian/Fedora en NixOS werkt. De versie
  zonder flakes gebruikt het nixpkgs van je systeem; op NixOS 25.11 is chromadb ouder (1.3).
  Gebruik die computer dan liever niet als lezer van een index die op Debian is gemaakt.
- Manpages zoekt docrag op NixOS in /run/current-system/sw/share/man en in je gebruikersprofiel.
- De Debian-handboeken (debian-handbook, debian-reference) bestaan niet op NixOS; die worden
  overgeslagen.
- Ollama op NixOS: `services.ollama.enable = true;`

## Verwijderen

    sudo apt purge docrag     # Debian / Ubuntu
    sudo dnf remove docrag    # Fedora

/var/lib/docrag verdwijnt. Je index (~/.local/share/docrag), config (~/.config/docrag)
en chats blijven staan.
