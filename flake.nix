{
  description = "Sangulum Engine Linux development shell and formatter";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/d5cc6833999746cffdfe0598f7bc801a57b887a9";

  outputs =
    { nixpkgs, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
    in
    {
      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          releases = {
            x86_64-linux = {
              host = "linux-x86_64";
              hash = "sha256-Y0cJpd89zqC2kirW1IxCbP6SmH8UV8ShPmeKtJFc8as=";
            };
            aarch64-linux = {
              host = "linux-arm64";
              hash = "sha256-23VckSod5UFSuhy3vrzAz3JmNWQW308p5lDfO66Wo4c=";
            };
          };
          release = releases.${system} or (throw "Blood is not packaged for ${system}");
          blood = pkgs.stdenvNoCC.mkDerivation (finalAttrs: {
            pname = "blood";
            version = "0.0.30";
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
          clang = pkgs.symlinkJoin {
            name = "clang-with-lld-${pkgs.clang.version}";
            paths = [ pkgs.clang ];
            postBuild = ''
              ln -s "${pkgs.lld}/bin/ld.lld" "$out/bin/ld.lld-${pkgs.lib.versions.major pkgs.lld.version}"
            '';
          };
        in
        {
          default = pkgs.mkShellNoCC {
            env = {
              BLOOD_CC = "${clang}/bin/clang";
              BLOOD_TOOLCHAIN_AUTO = "0";
              SANGULUM_BLOOD_V1_PATH = pkgs.lib.makeBinPath [
                blood
                clang
                pkgs.coreutils
                pkgs.findutils
                pkgs.git
                pkgs.gnutar
                pkgs.bashInteractive
              ];
            };

            packages = [
              blood
              pkgs.bashInteractive
              pkgs.bubblewrap
              clang
              pkgs.coreutils
              pkgs.deadnix
              pkgs.editorconfig-checker
              pkgs.findutils
              pkgs.git
              pkgs.gnutar
              pkgs.jq
              pkgs.just
              pkgs.nix
              pkgs.nixfmt
              pkgs.biome
              pkgs.python3
              pkgs.ripgrep
              pkgs.shfmt
              pkgs.statix
            ];

            shellHook = ''
              export PATH="$SANGULUM_BLOOD_V1_PATH:$PATH:$PWD/build"
            '';
          };
        }
      );
      formatter = forAllSystems (system: nixpkgs.legacyPackages.${system}.nixfmt-tree);
    };
}
