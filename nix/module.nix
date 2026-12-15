# NixOS-module voor docrag.
#
#   programs.docrag.enable = true;
#
# Installeert docrag (met menu-item en icoon). De rest is optioneel en draait per gebruiker
# (systemd --user), net als bij het deb/rpm-pakket:
#   programs.docrag.web.enable    webinterface altijd aan op http://127.0.0.1:8484
#   programs.docrag.update.enable desktop ("maker"): wekelijks documentatie ophalen en indexeren
#   programs.docrag.pull.enable   laptop ("reader"): wekelijks de index uit de gedeelde map ophalen
{ config, lib, pkgs, ... }:

let
  cfg = config.programs.docrag;
  exe = "${cfg.package}/bin/docrag";
  systemctl = "${pkgs.systemd}/bin/systemctl";
in
{
  options.programs.docrag = {
    enable = lib.mkEnableOption "docrag, offline vraagbaak over Linux-documentatie";

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { };
      defaultText = lib.literalExpression "pkgs.callPackage ./package.nix { }";
      description = "Het docrag-pakket.";
    };

    web.enable = lib.mkEnableOption "de webinterface als gebruikersdienst (http://127.0.0.1:8484)";

    update = {
      enable = lib.mkEnableOption "wekelijks documentatie ophalen en indexeren (voor de computer met rol maker)";
      schedule = lib.mkOption {
        type = lib.types.str;
        default = "Mon 03:17";
        description = "Wanneer (systemd OnCalendar).";
      };
    };

    pull = {
      enable = lib.mkEnableOption "wekelijks de index ophalen (voor een computer met rol reader of ssh)";
      schedule = lib.mkOption {
        type = lib.types.str;
        default = "Tue 12:17";
        description = "Wanneer (systemd OnCalendar).";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    # manpages van het systeem beschikbaar houden, zodat docrag ze kan indexeren
    documentation.man.enable = lib.mkDefault true;

    systemd.user.services.docrag-web = lib.mkIf cfg.web.enable {
      description = "docrag webinterface (http://127.0.0.1:8484)";
      after = [ "network-online.target" ];
      wantedBy = [ "default.target" ];
      serviceConfig = {
        ExecStart = "${exe} serve";
        Restart = "on-failure";
        RestartSec = 5;
      };
    };

    systemd.user.services.docrag-update = lib.mkIf cfg.update.enable {
      description = "docrag documentatie ophalen en indexeren";
      after = [ "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${exe} update";
        ExecStartPost = "-${systemctl} --user try-restart docrag-web.service";
      };
    };
    systemd.user.timers.docrag-update = lib.mkIf cfg.update.enable {
      description = "docrag wekelijks bijwerken";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = cfg.update.schedule;
        Persistent = true;
        RandomizedDelaySec = "30m";
      };
    };

    systemd.user.services.docrag-pull = lib.mkIf cfg.pull.enable {
      description = "docrag index ophalen (uit gedeelde map of via ssh)";
      after = [ "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${exe} sync";
        ExecStartPost = "-${systemctl} --user try-restart docrag-web.service";
      };
    };
    systemd.user.timers.docrag-pull = lib.mkIf cfg.pull.enable {
      description = "docrag index wekelijks ophalen";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = cfg.pull.schedule;
        Persistent = true;
        RandomizedDelaySec = "30m";
      };
    };
  };
}
