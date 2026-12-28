{ inputs, pkgs, ... }:
let
  system = pkgs.stdenv.hostPlatform.system;
  releases = {
    x86_64-linux = {
      host = "linux-x86_64";
      hash = "sha256-DF6Qh37aKhdFANvgLzezWwxedxp+YJGbPrQstRf9foQ=";
    };
    aarch64-linux = {
      host = "linux-arm64";
      hash = "sha256-aKDdCfQ4buijnEEghX4BX8lK+hgwypg0G7eg+ylLIkk=";
    };
  };
  release = releases.${system} or (throw "Blood is not packaged for ${system}");
  blood = pkgs.stdenvNoCC.mkDerivation (finalAttrs: {
    pname = "blood";
    version = "0.0.25";
    src = pkgs.fetchurl {
      url = "https://github.com/anomalyco/blood/releases/download/v${finalAttrs.version}/blood-${finalAttrs.version}-${release.host}.tar.gz";
      inherit (release) hash;
    };
    nativeBuildInputs = [ pkgs.autoPatchelfHook ];
    buildInputs = [ pkgs.stdenv.cc.cc.lib ];
    dontUnpack = true;
    dontStrip = true;
    dontAutoPatchelf = true;
    installPhase = ''
      mkdir -p "$out/bin" "$out/libexec/blood"
      tar -xzf "$src" -C "$out/libexec/blood"
      autoPatchelf "$out/libexec/blood/blood" "$out/libexec/blood/blood-dev"
      ln -s "$out/libexec/blood/blood" "$out/bin/blood"
    '';
  });
in
{
  devenv.latestVersion = "2.4.0";

  env = {
    BLOOD_CC = "${pkgs.clang}/bin/clang";
    BLOOD_TOOLCHAIN_AUTO = "0";
    SANGULUM_BLOOD_V1_PATH = pkgs.lib.makeBinPath [
      blood
      pkgs.clang
      pkgs.coreutils
      pkgs.bashInteractive
    ];
  };
  enterShell = ''
    export PATH="$PATH:$DEVENV_ROOT/build"
  '';

  packages = [
    inputs.project-check.packages.${system}.project-check
    blood
    pkgs.age
    pkgs.bashInteractive
    pkgs.clang
    pkgs.coreutils
    pkgs.deadnix
    pkgs.editorconfig-checker
    pkgs.findutils
    pkgs.git
    pkgs.gnutar
    pkgs.husky
    pkgs.jq
    pkgs.just
    pkgs.nix
    pkgs.nixfmt
    pkgs.biome
    pkgs.python3
    pkgs.ripgrep
    pkgs.secretspec
    pkgs.shfmt
    pkgs.sops
    pkgs.statix
  ]
  ++ pkgs.lib.optional (inputs ? tabula) inputs.tabula.packages.${system}.tabula;
}
