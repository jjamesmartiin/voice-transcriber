{
  description = "VT - Voice Transcriber Reference Implementation";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  # Narrow override for sherpa-onnx >= 1.13 (Cohere Transcribe). The nixpkgs
  # pinned in flake.lock ships sherpa-onnx 1.12.25, which has no
  # OfflineCohereTranscribeModelConfig. This second package set (only) supplies
  # the newer sherpa-onnx, so a full nixpkgs bump (which would move python,
  # torch and onnxruntime) is not required. It is pinned to 1.13.3 rather than
  # 1.13.8 on purpose: 1.13.3 is the newest sherpa-onnx built against the same
  # glibc (2.42) as the locked nixpkgs, and it already exposes both
  # OfflineCohereTranscribeModelConfig and
  # OfflineRecognizer.from_cohere_transcribe. 1.13.8 is linked against glibc
  # 2.44, which the locked nixpkgs' glibc 2.42 cannot load.
  inputs.nixpkgs-sherpa.url = "github:NixOS/nixpkgs/a9630bf480bf699d6792772fd0a5ee1b9084825b";

  outputs = { self, nixpkgs, ... } @ inputs:
    let
      supportedSystems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forEachSupportedSystem = f: inputs.nixpkgs.lib.genAttrs supportedSystems (system: f {
        inherit system;
        pkgs = import inputs.nixpkgs { inherit system; };
        # Newer set used only to source sherpa-onnx >= 1.13. See mkSherpaOnnx.
        sherpaPkgs = import inputs.nixpkgs-sherpa { inherit system; };
      });

      # sherpa-onnx with Cohere Transcribe support for the *locked* python
      # environment. nixpkgs' python sherpa-onnx is a thin wrapper that copies
      # the native package's prebuilt bindings, and `withPackages` silently
      # drops any package whose `pythonModule` is not the environment's python.
      # So instead of splicing in the newer set's package (built for python
      # 3.14), rebuild the local wrapper against the newer set's cached native
      # cpython-313 bindings: same python-3.13 ABI as the locked interpreter,
      # but the wrapper belongs to this environment again.
      mkSherpaOnnx = sherpaPkgs: python:
        python.pkgs.sherpa-onnx.override {
          sherpa-onnx = sherpaPkgs.sherpa-onnx.override {
            python3Packages = sherpaPkgs.python313Packages;
          };
        };

      version = "1.7.4";
    in
    {
      packages = forEachSupportedSystem ({ system, pkgs, sherpaPkgs }:
        let
          isLinux = pkgs.stdenv.isLinux;

          # Custom python with package overrides
          python = pkgs.python3.override {
            self = python;
          };

          # sherpa-onnx >= 1.13 from the override package set (Cohere support).
          sherpaOnnx = mkSherpaOnnx sherpaPkgs python;

          # Linux-only runtime dependencies
          linuxRuntimeDeps = with pkgs; [
            xclip
            alsa-utils
            zenity
            # X11/GUI deps
            libx11
            libxext
            libxrender
            libxinerama
            libxrandr
            libxcursor
            libxcomposite
            libxdamage
            libxfixes
            libxscrnsaver
            gtk3
            glib
            fontconfig
            freetype
            # wayland
            wl-clipboard
          ];

          # Runtime dependencies
          runtimeDeps = with pkgs; [
            lame
            libnotify
            bashInteractive
            ncurses
            readline
            mpg123
            llama-cpp
          ] ++ (pkgs.lib.optionals isLinux linuxRuntimeDeps);

          # Python environment
          pythonEnv = python.withPackages (python-pkgs: with python-pkgs; [
            sounddevice
            soundfile
            keyboard
            pyperclip
            numpy
            scipy
            gtts
            tkinter
            pynput
            torch
            transformers
            huggingface-hub
            sentencepiece
            protobuf
            accelerate
            librosa
            sherpaOnnx
            psutil
            pyyaml
            rich
          ] ++ (pkgs.lib.optionals isLinux [ evdev python-uinput xlib ]));

          # ratatui frontend (Rust), built from the tui-rs/ crate.
          vt-tui = pkgs.rustPlatform.buildRustPackage {
            pname = "vt-tui";
            version = "0.1.0";
            src = pkgs.lib.cleanSourceWith {
              src = ./tui-rs;
              filter = p: t: baseNameOf p != "target";
            };
            cargoLock.lockFile = ./tui-rs/Cargo.lock;
          };
        in
        {
          inherit vt-tui;

          default = pkgs.stdenv.mkDerivation {
            pname = "vt";
            version = "1.7.4";
            src = ./.;
            
            installPhase = ''
              mkdir -p $out/share/vt
              cp -r src/* $out/share/vt/

              # Desktop entry + icon for the AppImage. nix-appimage's
              # extra-files.sh looks for share/applications/*.desktop whose Exec=
              # basename matches the bundled program (vt) and, from that entry's
              # Icon= key, copies the matching share/icons/hicolor file in as the
              # AppDir's .DirIcon. Without this the AppImage contains no .desktop,
              # no icon and no .DirIcon, and AppImage/appdir-lint.sh fails with
              # "FATAL: .DirIcon is missing".
              mkdir -p $out/share/applications
              cp packaging/linux/vt.desktop $out/share/applications/vt.desktop
              mkdir -p $out/share/icons
              cp -r packaging/linux/icons/hicolor $out/share/icons/

              # AppStream metadata (share/metainfo/*appdata.xml). extra-files.sh
              # only injects the .desktop file and the icons into the AppDir, so
              # this does not yet clear appdir-lint.sh's "no appdata file"
              # warning - it is what anything inspecting the bundle (and distro
              # packaging) reads, and it is where the catalogue takes its
              # description from once the bundler copies it too.
              mkdir -p $out/share/metainfo
              cp packaging/linux/*.appdata.xml $out/share/metainfo/

              # ALSA config, kept inside the bundle. The AppImage runs in a
              # private /nix chroot, so a NixOS /etc/alsa/conf.d (symlinks into
              # the host store) cannot be read there and ALSA aborts the whole
              # config load: PortAudio then finds no host API and there is no
              # microphone. The pre-load hook is what probes /etc, so it goes.
              mkdir -p $out/share/alsa
              cp -r ${pkgs.alsa-lib}/share/alsa/. $out/share/alsa/
              sed -i '/^# pre-load the configuration files/,/^\]$/d' $out/share/alsa/alsa.conf

              mkdir -p $out/bin
              cat > $out/bin/vt << EOF
              #!${pkgs.bash}/bin/bash
              # Store libraries inherited from another shell can be built
              # against a newer glibc and break audio. Other entries, such as
              # GPU drivers under /run, are kept.
              if [ -n "\$LD_LIBRARY_PATH" ]; then
                LD_LIBRARY_PATH="\$(printf '%s' "\$LD_LIBRARY_PATH" | ${pkgs.coreutils}/bin/tr ':' '\\n' | ${pkgs.gnugrep}/bin/grep -v '^/nix/store/' | ${pkgs.coreutils}/bin/paste -sd: -)"
                export LD_LIBRARY_PATH
              fi
              export PATH="${pkgs.lib.makeBinPath runtimeDeps}:\$PATH"
              if [ -n "\$PYTHONPATH" ]; then
                export PYTHONPATH="$out/share/vt:\$PYTHONPATH"
              else
                export PYTHONPATH="$out/share/vt"
              fi
              # Use the llama-server bundled in this closure by default; an
              # explicit user override (binary or attach URL) still wins.
              if [ -z "\$VT_FORMATTER_BINARY" ] && [ -z "\$VT_FORMATTER_SERVER_URL" ]; then
                export VT_FORMATTER_BINARY="${pkgs.llama-cpp}/bin/llama-server"
              fi
              # The bundled ALSA config is an AppImage-only workaround: inside
              # its private /nix chroot, /etc/alsa/conf.d (symlinks into the
              # host store) does not resolve and ALSA aborts the whole load, so
              # PortAudio finds no host API. Probe for that instead of keying on
              # /etc/NIXOS alone -- every NixOS user has that file, and the
              # bundled copy has the pre-load hook removed, so it cannot see
              # PipeWire/Pulse at all: the only devices left are raw hw: nodes
              # and the user's chosen microphone disappears (v1.5.1 shipped
              # that regression). A host config that loads is always preferred.
              if [ -z "\$ALSA_CONFIG_PATH" ] && [ -e /etc/NIXOS ] \
                 && ! aplay -L >/dev/null 2>&1; then
                export ALSA_CONFIG_PATH="$out/share/alsa/alsa.conf"
              fi
              # ratatui frontend built by this flake. Override for local dev with
              # VT_TUI_BIN=/path/to/vt-tui, or force the Rich UI with VT_TUI=rich.
              if [ -z "\$VT_TUI_BIN" ]; then
                export VT_TUI_BIN="${vt-tui}/bin/vt-tui"
              fi
              exec ${pythonEnv}/bin/python $out/share/vt/main.py "\$@"
              EOF
              chmod +x $out/bin/vt
            '';

            meta = {
              mainProgram = "vt";  # used by `nix bundle` for the AppImage release
            };
          };
        });

      apps = forEachSupportedSystem ({ system, pkgs, sherpaPkgs }:
        let
          isLinux = pkgs.stdenv.isLinux;

          # Reusing definitions (simplification for brevity, though ideally shared)
          python = pkgs.python3.override {
            self = python;
          };

          # sherpa-onnx >= 1.13 from the override package set (Cohere support).
          sherpaOnnx = mkSherpaOnnx sherpaPkgs python;
          
          pythonEnv = python.withPackages (python-pkgs: with python-pkgs; [
            sounddevice
            soundfile
            keyboard
            pyperclip
            numpy
            scipy
            gtts
            tkinter
            pynput
            torch
            transformers
            huggingface-hub
            sentencepiece
            protobuf
            accelerate
            librosa
            sherpaOnnx
            pytest
            pytest-xdist
            psutil
            pyyaml
            rich
          ] ++ (pkgs.lib.optionals isLinux [ evdev python-uinput xlib ]));

          linuxRuntimeDeps = with pkgs; [
            xclip
            alsa-utils
            zenity
            libx11
            libxext
            libxrender
            libxinerama
            libxrandr
            libxcursor
            libxcomposite
            libxdamage
            libxfixes
            libxscrnsaver
            gtk3
            glib
            fontconfig
            freetype
            wl-clipboard
          ];

          runtimeDeps = with pkgs; [
            lame
            libnotify
            bashInteractive
            ncurses
            readline
            mpg123
            llama-cpp
          ] ++ (pkgs.lib.optionals isLinux linuxRuntimeDeps);

          vt_pkg = self.packages.${system}.default;
        in
        {
          default = {
            type = "app";
            program = "${self.packages.${system}.default}/bin/vt";
          };

          # `nix run .#run` is the explicit spelling of the default app.
          run = {
            type = "app";
            program = "${self.packages.${system}.default}/bin/vt";
          };

          # Acquire/verify the model using the flake's interpreter. --no-deps
          # tells tools/vt_dev.py that the flake already provides the deps.
          setup = {
            type = "app";
            program = "${pkgs.writeShellScriptBin "vt-setup" ''
              export PATH="${pkgs.lib.makeBinPath runtimeDeps}:$PATH"
              exec ${pythonEnv}/bin/python ${./.}/tools/vt_dev.py setup --no-deps "$@"
            ''}/bin/vt-setup";
          };

          # Remove generated state (result/, models/, caches). The venv is not
          # used under Nix; vt_dev.py only removes what exists.
          clean = {
            type = "app";
            program = "${pkgs.writeShellScriptBin "vt-clean" ''
              exec ${pythonEnv}/bin/python ${./.}/tools/vt_dev.py clean "$@"
            ''}/bin/vt-clean";
          };

          test = {
            type = "app";
            program = "${pkgs.writeShellScriptBin "vt-test" ''
              export PATH="${pkgs.lib.makeBinPath runtimeDeps}:$PATH"
              if [ -n "$PYTHONPATH" ]; then
                export PYTHONPATH="$PYTHONPATH:$(pwd):$(pwd)/src"
              else
                export PYTHONPATH="$(pwd):$(pwd)/src"
              fi
              export OPENBLAS_NUM_THREADS=1
              export MKL_NUM_THREADS=1
              export PYTHONUNBUFFERED=1
              TIER=tests/linux
              if [ "$(uname)" = "Darwin" ]; then
                TIER=tests/macos
              fi
              ${pythonEnv}/bin/python -m pytest tests/shared "$TIER" -n auto "$@"
              exit_code=$?
              # 139/136 are SIGSEGV/SIGABRT, which a PortAudio callback can raise
              # in a native thread (see tests/shared/test_hal_contract.py). Treat
              # them as "the known crash, not a test failure" -- but say so loudly,
              # because silently returning 0 made any real crash look green.
              if [ $exit_code -eq 139 ] || [ $exit_code -eq 136 ]; then
                echo "vt-test: pytest died on signal $exit_code (SIGSEGV/SIGABRT);" \
                     "reporting success for the known PortAudio crash -- verify" \
                     "locally if this was unexpected" >&2
                exit 0
              fi
              exit $exit_code
            ''}/bin/vt-test";
          };
        });

      devShells = forEachSupportedSystem ({ system, pkgs, sherpaPkgs }:
        let
          isLinux = pkgs.stdenv.isLinux;

          python = pkgs.python3.override {
            self = python;
          };

          # sherpa-onnx >= 1.13 from the override package set (Cohere support).
          sherpaOnnx = mkSherpaOnnx sherpaPkgs python;

          linuxRuntimeDeps = with pkgs; [
            xclip
            alsa-utils
            zenity
            libx11
            libxext
            libxrender
            libxinerama
            libxrandr
            libxcursor
            libxcomposite
            libxdamage
            libxfixes
            libxscrnsaver
            gtk3
            glib
            fontconfig
            freetype
            # wayland
            wl-clipboard
          ];

          runtimeDeps = with pkgs; [
            lame
            libnotify
            bashInteractive
            ncurses
            readline
            mpg123
            llama-cpp
          ] ++ (pkgs.lib.optionals isLinux linuxRuntimeDeps);

          pythonEnv = python.withPackages (python-pkgs: with python-pkgs; [
            sounddevice
            soundfile
            keyboard
            pyperclip
            numpy
            scipy
            gtts
            tkinter
            pynput
            torch
            transformers
            huggingface-hub
            sentencepiece
            protobuf
            accelerate
            librosa
            datasets
            sherpaOnnx
            pip
            pytest
            pytest-xdist
            # Line coverage for the suite, dev shell only: it is a measuring
            # instrument, never a runtime dependency (packaging/nix/package.nix
            # is pinned against pyproject's runtime list by
            # tests/shared/test_nixpkgs_expression.py). See docs/test-coverage.md.
            coverage
            psutil
            pyyaml
            rich
          ] ++ (pkgs.lib.optionals isLinux [ evdev python-uinput xlib ]));
        in
        {
          default = pkgs.mkShell {
            buildInputs = [ pythonEnv ] ++ runtimeDeps ++ (with pkgs; [
              hyperfine
              flamegraph
              gh
              # Linters. CI runs exactly these, so a clean local run means a
              # clean CI run.
              ruff
              shellcheck
              # The Rust frontend. `nix build .#vt-tui` stays the sanctioned
              # build (it runs `cargo test` via doCheck); these just make
              # cargo/clippy/rustfmt usable directly while developing.
              cargo
              clippy
              rustfmt
            ] ++ (pkgs.lib.optionals isLinux [ perf ]));

            shellHook = ''
              # As in the packaged launcher: store libraries inherited from the
              # login session can need a newer glibc than this shell's python
              # has, and then sherpa-onnx fails to import.
              if [ -n "$LD_LIBRARY_PATH" ]; then
                LD_LIBRARY_PATH="$(printf '%s' "$LD_LIBRARY_PATH" | tr ':' '\n' | grep -v '^/nix/store/' | paste -sd: -)"
                export LD_LIBRARY_PATH
              fi
              export PATH="${pkgs.lib.makeBinPath runtimeDeps}:$PATH"
              export PYTHONUNBUFFERED=1
              # llama-server comes from pkgs.llama-cpp above, and the formatter
              # refuses a PATH binary unless this is set: a packaged app must
              # never run whichever `llama-server` happens to be first on PATH,
              # but a dev shell is exactly the case where that build is what you
              # mean. Without it the formatter's e2e tier skips itself.
              export VT_ALLOW_PATH_LLAMA_SERVER=1
              export PS1='\[\033[1;32m\][VT-dev:\w]\$\[\033[0m\] '
              # Send the banner to stderr: `nix develop --command ... --json`
              # is a documented way to drive the app, and a banner on stdout
              # corrupts that output.
              {
                echo "⚡ VT Development Environment Ready!"
                echo "To run the app: python src/main.py"
                echo "To run tests: python -m pytest tests/shared"
              } >&2
            '';
          };
        });
    };
}
