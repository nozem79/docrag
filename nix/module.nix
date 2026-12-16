# NixOS module for docrag.
#
#   programs.docrag.enable = true;
#
# Installs docrag (with menu entry and icon). The rest is optional and runs per user
# (systemd --user), just like with the deb/rpm package:
#   programs.docrag.web.enable    web interface always on at http://127.0.0.1:8484
#   programs.docrag.update.enable desktop ("maker"): fetch and index documentation weekly
#   programs.docrag.pull.enable   laptop ("reader"): fetch the index from the shared folder weekly
{ config, lib, pkgs, ... }:

let
  cfg = config.programs.docrag;
  exe = "${cfg.package}/bin/docrag";
  systemctl = "${pkgs.systemd}/bin/systemctl";
in
{
  options.programs.docrag = {
    enable = lib.mkEnableOption "docrag, offline help desk for Linux documentation";

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { };
      defaultText = lib.literalExpression "pkgs.callPackage ./package.nix { }";
      description = "The docrag package.";
    };

    web.enable = lib.mkEnableOption "the web interface as a user service (http://127.0.0.1:8484)";

    update = {
      enable = lib.mkEnableOption "fetching and indexing documentation weekly (for the computer with role maker)";
      schedule = lib.mkOption {
        type = lib.types.str;
        default = "Mon 03:17";
        description = "When (systemd OnCalendar).";
      };
    };

    pull = {
      enable = lib.mkEnableOption "fetching the index weekly (for a computer with role reader or ssh)";
      schedule = lib.mkOption {
        type = lib.types.str;
        default = "Tue 12:17";
        description = "When (systemd OnCalendar).";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    # keep the system's manpages available, so docrag can index them
    documentation.man.enable = lib.mkDefault true;

    systemd.user.services.docrag-web = lib.mkIf cfg.web.enable {
      description = "docrag web interface (http://127.0.0.1:8484)";
      after = [ "network-online.target" ];
      wantedBy = [ "default.target" ];
      serviceConfig = {
        ExecStart = "${exe} serve";
        Restart = "on-failure";
        RestartSec = 5;
      };
    };

    systemd.user.services.docrag-update = lib.mkIf cfg.update.enable {
      description = "docrag fetch and index documentation";
      after = [ "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${exe} update";
        ExecStartPost = "-${systemctl} --user try-restart docrag-web.service";
      };
    };
    systemd.user.timers.docrag-update = lib.mkIf cfg.update.enable {
      description = "docrag weekly update";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = cfg.update.schedule;
        Persistent = true;
        RandomizedDelaySec = "30m";
      };
    };

    systemd.user.services.docrag-pull = lib.mkIf cfg.pull.enable {
      description = "docrag fetch index (from shared folder or via ssh)";
      after = [ "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${exe} sync";
        ExecStartPost = "-${systemctl} --user try-restart docrag-web.service";
      };
    };
    systemd.user.timers.docrag-pull = lib.mkIf cfg.pull.enable {
      description = "docrag fetch index weekly";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = cfg.pull.schedule;
        Persistent = true;
        RandomizedDelaySec = "30m";
      };
    };
  };
}
