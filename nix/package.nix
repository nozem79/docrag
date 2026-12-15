# docrag als Nix-pakket.
# Bouwt geen eigen Python-omgeving zoals het deb/rpm-pakket: alle onderdelen komen uit nixpkgs.
{
  lib,
  python3Packages,
  wrapGAppsHook3,
  gobject-introspection,
  gtk3,
  webkitgtk_4_1,
  libsoup_3,
  glib-networking,
  git,
  rsync,
  openssh,
  man,
  procps,
  xdg-utils,
  # Qt meenemen voor pywebview? Niet nodig: docrag gebruikt GTK. Scheelt ruim 1 GB.
  withQt ? false,
}:

let
  version = lib.fileContents ../VERSION;

  # pywebview uit nixpkgs trekt standaard Qt (pyside6) mee; voor GTK is dat overbodig.
  noQt = d: !(builtins.elem (d.pname or "") [ "pyside6" "qtpy" ]);
  pywebview =
    if withQt then
      python3Packages.pywebview
    else
      python3Packages.pywebview.overridePythonAttrs (old: {
        dependencies = lib.filter noQt (old.dependencies or [ ]);
        propagatedBuildInputs = lib.filter noQt (old.propagatedBuildInputs or [ ]);
      });

  # programma's die docrag zelf aanroept
  runtimeTools = [ git rsync openssh man procps xdg-utils ];
in
python3Packages.buildPythonApplication {
  pname = "docrag";
  inherit version;
  pyproject = false;

  src = lib.fileset.toSource {
    root = ./..;
    fileset = lib.fileset.unions [
      ../src/docrag.py
      ../src/docrag_web.py
      ../src/docrag.html
      ../src/sources.toml
      ../HANDLEIDING.md
      ../VERSION
      ../packaging/desktop
    ];
  };

  nativeBuildInputs = [ wrapGAppsHook3 gobject-introspection ];
  buildInputs = [ gtk3 webkitgtk_4_1 libsoup_3 glib-networking ];

  dependencies = (with python3Packages; [
    chromadb
    pygobject3
    beautifulsoup4
    lxml
  ]) ++ [ pywebview ];

  dontBuild = true;

  installPhase = ''
    runHook preInstall

    install -Dm644 -t $out/share/docrag \
      src/docrag.py src/docrag_web.py src/docrag.html src/sources.toml
    install -Dm644 HANDLEIDING.md $out/share/doc/docrag/HANDLEIDING.md

    # Klein startscript; wrapPythonPrograms zet er straks de Python-modules bij.
    mkdir -p $out/bin
    cat > $out/bin/docrag <<EOF
    #!${python3Packages.python.interpreter}
    import runpy, sys
    sys.path.insert(0, "$out/share/docrag")
    runpy.run_path("$out/share/docrag/docrag.py", run_name="__main__")
    EOF
    chmod +x $out/bin/docrag

    install -Dm644 packaging/desktop/docrag.desktop $out/share/applications/docrag.desktop
    install -Dm644 packaging/desktop/docrag.svg $out/share/icons/hicolor/scalable/apps/docrag.svg

    runHook postInstall
  '';

  # De GTK-instellingen (typelibs, schema's) één keer via de Python-wrapper zetten, niet dubbel.
  dontWrapGApps = true;
  preFixup = ''
    makeWrapperArgs+=(
      "''${gappsWrapperArgs[@]}"
      --prefix PATH : ${lib.makeBinPath runtimeTools}
      --set-default PYWEBVIEW_GUI gtk
    )
  '';

  # Snelle controle tijdens het bouwen: start docrag en vraag de versie op.
  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    HOME=$TMPDIR $out/bin/docrag --version | grep -q "${version}"
    runHook postInstallCheck
  '';

  meta = {
    description = "Offline vraagbaak over Linux-documentatie (Debian, Ubuntu, Fedora, Nix/NixOS) met Ollama";
    license = lib.licenses.gpl3Plus;
    homepage = "https://github.com/nozem79/docrag";
    platforms = lib.platforms.linux;
    mainProgram = "docrag";
  };
}
