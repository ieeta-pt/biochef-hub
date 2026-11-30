# Aioli

`aioli.mjs` is a build of [Aioli](https://github.com/biowasm/aioli) by Robert Aboukhalil, released under the MIT License (see [LICENSE](LICENSE)). The execution benchmark page (`../execution_times_aioli.html`) uses it to run the WebAssembly builds in the browser.

It is closest to `@biowasm/aioli` 3.2.3 on npm, whose `dist/aioli.mjs` is identical to that of 3.2.2. It is not a copy of that release: it was rebuilt with these changes.

- A tool can be given a `scriptUrl`, the URL of its Emscripten JavaScript, instead of loading it from the biowasm CDN.
- A tool can be given `runtimeFiles`, a map from file name to URL, used to locate its `.wasm` and `.data` files. A file not in the map is refused.
- The `outputMode` option sets where a command's stdout goes: `capture` (the default, as before), `discard` (`/dev/null`) or `file` (`aioli.output` in the virtual filesystem).
- An error thrown by `callMain` is no longer caught and logged; it reaches the caller.
