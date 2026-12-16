{
  description = "docrag - offline help desk for Linux documentation with Ollama";

  # Its own nixpkgs (unstable): it has the same chromadb version as the deb/rpm package (1.5.x),
  # so a shared index stays compatible between Debian/Fedora and NixOS.
  # To use your system's nixpkgs instead, set in your own flake:  inputs.docrag.inputs.nixpkgs.follows = "nixpkgs";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAll = f: nixpkgs.lib.genAttrs systems (s: f nixpkgs.legacyPackages.${s});
    in
    {
      packages = forAll (pkgs: rec {
        docrag = pkgs.callPackage ./nix/package.nix { };
        default = docrag;
      });

      apps = forAll (pkgs: {
        default = {
          type = "app";
          program = "${self.packages.${pkgs.stdenv.hostPlatform.system}.docrag}/bin/docrag";
        };
      });

      overlays.default = final: prev: {
        docrag = final.callPackage ./nix/package.nix { };
      };

      nixosModules.default = { pkgs, ... }: {
        imports = [ ./nix/module.nix ];
        programs.docrag.package = nixpkgs.lib.mkDefault self.packages.${pkgs.stdenv.hostPlatform.system}.docrag;
      };
    };
}
