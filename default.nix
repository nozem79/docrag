# Zonder flakes: nix-build   of   nix-env -f . -i docrag
{ pkgs ? import <nixpkgs> { } }:
pkgs.callPackage ./nix/package.nix { }
