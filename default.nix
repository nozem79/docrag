# Without flakes: nix-build   or   nix-env -f . -i docrag
{ pkgs ? import <nixpkgs> { } }:
pkgs.callPackage ./nix/package.nix { }
