# Aioli

`aioli.mjs` is a build of [Aioli](https://github.com/biowasm/aioli) by Robert Aboukhalil, released under the MIT License (see [LICENSE](LICENSE)). The execution benchmark page (`../execution_times_aioli.html`) uses it to run the WebAssembly builds in the browser.

It is `dist/aioli.mjs` from commit [`07559a1`](https://github.com/WildBunnie/aioli/commit/07559a132cc5cf5e3ae7553e3f9ad2429d823b9d) of the fork [WildBunnie/aioli](https://github.com/WildBunnie/aioli) (branch `benchmarks`), unchanged. The fork is based on Aioli commit [`6567d5c`](https://github.com/biowasm/aioli/commit/6567d5c28999952b07be5643bf8f23ef151a9f3a), one commit before the `v3.2.3` tag, and adds these changes.

- A tool can be given a `scriptUrl`, the URL of its Emscripten JavaScript, instead of loading it from the biowasm CDN.
- A tool can be given `runtimeFiles`, a map from file name to URL, used to locate its `.wasm` and `.data` files. A file not in the map is refused.
- The `outputMode` option sets where a command's stdout goes: `capture` (the default, as before), `discard` (`/dev/null`) or `file` (`aioli.output` in the virtual filesystem).
- An error thrown by `callMain` is no longer caught and logged; it reaches the caller.
