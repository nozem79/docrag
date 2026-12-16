# docrag as a Nix package.
# Unlike the deb/rpm package it builds no Python environment of its own: everything comes from nixpkgs.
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
  # Include Qt for pywebview? Not needed: docrag uses GTK. Saves more than 1 GB.
  withQt ? false,
}:

let
  version = lib.fileContents ../VERSION;

  # pywebview from nixpkgs pulls in Qt (pyside6) by default; with GTK that is unnecessary.
  noQt = d: !(builtins.elem (d.pname or "") [ "pyside6" "qtpy" ]);
  pywebview =
    if withQt then
      python3Packages.pywebview
    else
      python3Packages.pywebview.overridePythonAttrs (old: {
        dependencies = lib.filter noQt (old.dependencies or [ ]);
        propagatedBuildInputs = lib.filter noQt (old.propagatedBuildInputs or [ ]);
      });

  # programs that docrag runs itself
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
      ../src/docrag_i18n.py
      ../src/i18n
      ../src/docrag.html
      ../src/sources.toml
      ../MANUAL.md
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
      src/docrag.py src/docrag_web.py src/docrag_i18n.py src/docrag.html src/sources.toml
    install -Dm644 -t $out/share/docrag/i18n src/i18n/*.json
    install -Dm644 -t $out/share/doc/docrag MANUAL.md HANDLEIDING.md

    # Small launcher; wrapPythonPrograms adds the Python modules to it later.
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

  # Set the GTK environment (typelibs, schemas) once via the Python wrapper, not twice.
  dontWrapGApps = true;
  preFixup = ''
    makeWrapperArgs+=(
      "''${gappsWrapperArgs[@]}"
      --prefix PATH : ${lib.makeBinPath runtimeTools}
      --set-default PYWEBVIEW_GUI gtk
    )
  '';

  # Quick check during the build: start docrag and ask for its version.
  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    HOME=$TMPDIR $out/bin/docrag --version | grep -q "${version}"
    runHook postInstallCheck
  '';

  meta = {
    description = "Offline help desk for Linux documentation (Debian, Ubuntu, Fedora, Nix/NixOS) with Ollama";
    license = lib.licenses.gpl3Plus;
    homepage = "https://github.com/nozem79/docrag";
    platforms = lib.platforms.linux;
    mainProgram = "docrag";
  };
}
