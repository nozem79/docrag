{
  description = "docrag - offline vraagbaak over Linux-documentatie met Ollama";

  # Eigen nixpkgs (unstable): daarin zit dezelfde chromadb-versie als in het deb/rpm-pakket (1.5.x),
  # zodat een gedeelde index tussen Debian/Fedora en NixOS uitwisselbaar blijft.
  # Wil je het systeem-nixpkgs gebruiken: zet in je eigen flake  inputs.docrag.inputs.nixpkgs.follows = "nixpkgs";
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
