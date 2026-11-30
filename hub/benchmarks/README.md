# Reproducing the benchmarks

This directory contains the benchmark configurations, scripts, and datasets used in the evaluation of BioChef Hub.

There are two ways to reproduce the experiments:

1. Use the official BioChef registry (`registry.biochef.app`), which provides the currently published tool builds.
2. Use a local registry populated with the exact tool bundles used in the paper, available in the [Zenodo archive](https://doi.org/10.5281/zenodo.24686846), under `hub/tool-bundles/`.

## Requirements

- Python 3 and the dependencies listed in `hub/benchmarks/requirements.txt` (it includes `hub/requirements.txt`):

  ```bash
  pip install -r benchmarks/requirements.txt
  ```

- Node.js, which runs the WebAssembly builds outside the browser
- Firefox
- Google Chrome
- Docker, for the local registry
- `curl` and the NCBI [`datasets`](https://www.ncbi.nlm.nih.gov/datasets/docs/v2/download-and-install/) command-line tool, to fetch the datasets
- Linux on x86-64, to run the native builds, which are Linux x86-64 binaries

## Datasets

The `examples/` directory contains the benchmark configurations (`seqtk.yaml` and `fastp.yaml`), the input datasets, and the scripts used to prepare and analyse them.

The input datasets used in the experiments are included in the Zenodo archive under `hub/benchmarks/examples/files/`.

To download the source datasets and regenerate the input files, run `fetch_datasets.py` from the `examples/` directory:

```bash
cd hub/benchmarks/examples
python fetch_datasets.py
```

The script downloads the source FASTA and FASTQ datasets and generates input files of the sizes used in the benchmarks. The required download utilities must also be available.

## Running experiments with the official registry

The official registry, `registry.biochef.app`, is used by default, so no additional registry configuration is required.

From the `hub/` directory, run the execution benchmarks:

```bash
python hub.py benchmark execution-times run \
    --config benchmarks/examples/seqtk.yaml \
    --output seqtk.csv

python hub.py benchmark execution-times run \
    --config benchmarks/examples/fastp.yaml \
    --output fastp.csv
```

Compare the outputs of the WebAssembly and native builds:

```bash
python hub.py benchmark compare-outputs
```

The comparison reads the verified catalogue, `biochef-plugins-index:latest`, and pulls every operation it lists by its manifest digest into `tool-bundles/`. It records where the bundles came from in `tool-bundles/source.json`. A later run reuses that directory only if it came from the same registry; otherwise it stops, and the directory has to be removed first.

The benchmark results are saved in the specified CSV files, and the cross-build comparison reports are saved in the `reports/` directory.

## Reproducing the experiments with the archived tool bundles

To reproduce the experiments using the exact tool versions evaluated in the paper, download the [Zenodo archive](https://doi.org/10.5281/zenodo.24686846).

The tool bundles are located in `hub/tool-bundles/` in the archive. Extract the archive outside this repository, so that its `tool-bundles/` is not mistaken for the one `compare-outputs` downloads. These are the versions used for the experiments and should be used instead of retrieving the latest builds from the official registry.

### Start a local registry

From the `hub/` directory, start a local Docker Registry:

```bash
docker run -d \
    --name biochef-registry \
    -p 127.0.0.1:5000:5000 \
    -v "$(pwd)/registry-config.yml:/etc/docker/registry/config.yml:ro" \
    registry:2
```

`registry-config.yml` allows cross-origin requests from any origin (`Access-Control-Allow-Origin: *`), so that the benchmark page can read the registry. It is meant only for this local registry, which the command above binds to the loopback address; do not use it for a registry reachable from other machines.

### Publish the archived tool bundles

Publish the archived bundles to the local registry and generate its index:

```bash
python hub.py publish \
    --registry localhost:5000 \
    --registry-dir /path/to/archive/hub/tool-bundles

python publish-local-index.py \
    --registry localhost:5000 \
    --registry-dir /path/to/archive/hub/tool-bundles
```

Replace `/path/to/archive` with the directory where the archive was extracted. The local index has no signature and no digests, so on a loopback registry `compare-outputs` reads it instead of the verified catalogue and pulls each operation by its `latest` tag.

### Run the benchmarks and comparison

```bash
python hub.py benchmark execution-times run \
    --config benchmarks/examples/seqtk.yaml \
    --output seqtk.csv \
    --registry-url localhost:5000

python hub.py benchmark execution-times run \
    --config benchmarks/examples/fastp.yaml \
    --output fastp.csv \
    --registry-url localhost:5000

python hub.py benchmark compare-outputs \
    --registry-url localhost:5000 \
    --seed 3986
```

The benchmark results are saved in `seqtk.csv` and `fastp.csv`. The cross-build comparison reports are saved in the `reports/` directory.

## Plotting the results

The `examples/plot/` directory contains two scripts for generating performance plots.

`execution_times_plot_multiple.py` generates the combined figure for the `seqtk` and `fastp` benchmarks used in the paper. It requires both CSV files as positional arguments:

```bash
python benchmarks/examples/plot/execution_times_plot_multiple.py \
    seqtk.csv fastp.csv
```

`execution_times_plot.py` is a general-purpose script that generates a plot from a single benchmark CSV file, provided it follows the expected format:

```bash
python benchmarks/examples/plot/execution_times_plot.py seqtk.csv
```

For example, to plot the `fastp` results independently:

```bash
python benchmarks/examples/plot/execution_times_plot.py fastp.csv
```

Both scripts accept CSV files generated by the execution benchmark commands. The first is tailored to the `seqtk` and `fastp` results, while the second can be used with other benchmark results in the same CSV format.

## Tool versions used in the experiments

The following table lists the tools, versions, and artifact digests used in the evaluation. The digests identify the exact tool bundles published to the registry.

| Operation | Version | Operation digest | Native digest | WASM JavaScript digest | WASM binary digest |
|---|---|---|---|---|---|
| abpoa.align | 1.5.6-bc.2 | sha256:0490f4df5c80228829fdfb1d9de7ec20db1ea93868cae89ac83fd57876a31bdc | sha256:54d4123b3d8e5eea17f75f5ca1ef433077b47e47c08d74e59a7ead020fe5918e | sha256:d5e29410a052aeafdeda6c15e956660641771f3a34a9daa6b1e226b5f2d7bfb1 | sha256:3eb2a7414981a73d873b3efe2952aee32193c5819ea8274dc0e3bd962904f372 |
| aster.astral | 1.23.0-bc.3 | sha256:aea9034273e9028b60f84873bfc69fa3478ce4d373dfbc6ed4bc2553b1888dc8 | sha256:1d54dd470142268272e6bca332e099b5e55feb832a0ec758332d2f03f6c0cf15 | sha256:7108db83858f27ccda3887c1de51ccc9be4f8791ecc9863e5f15933c372235df | sha256:04bbdf733dcc1b790e3c75c17849b4d17331f68a99ef378f2ffa1b00b7e0a494 |
| aster.astral.pro | 1.23.0-bc.3 | sha256:d7fa9ae41dc6b0ff23638a30a709242db77497904973a9d564ed79b4cacb77cf | sha256:b33d39ce5f0642405e5242592248bed669acf5d4207af1d18c6ed897f52cd934 | sha256:5617c8d6397dc034cf0a2625b1129217bc0c593ec06eaa2abde2c535e7068151 | sha256:ebf31a6530dbbffefeeafe4ac5df938cb3ac1aad533e86f856d0fc0db255cecb |
| aster.caster.site | 1.23.0-bc.3 | sha256:13d777eaa3c70f11774ee5bba76eb04d184bdfbe700383996eeba88ea526ac62 | sha256:f9b4d9ed625bfac484bde24619e35026cdb4b15c250b0929ee9e0cca05baf8a8 | sha256:a68cc2e1a6dd45b604b4f96ec68ac5e1cd175c60c52ccf9ba3fe362c1ea97492 | sha256:880852a9e24bdb377344b08e42786d0dd900850c9f0f175eb2e6648506cc41f7 |
| aster.wastral | 1.23.0-bc.3 | sha256:2e2208ab03d9e897cd4e22f43f81c5171dfdfb83f7af9a45215b39d4e3e5eab9 | sha256:45cbd44069ad1830b3ff66ba2ba43aadbb224a1673c8cd582bae51af4bc9c304 | sha256:a002856c781ecd2cd01cc193df8c318eea997ee0020393f036b6f704b1f11535 | sha256:a54b193037239468816565acc9ffbb8ef9e7947e31c991a279ce3489fec8fbf8 |
| bcftools.annotate | 1.10-bc.1 | sha256:cf196d6d2c5e843d433d8d1c07879ec1d0ef654c95e9fcb39dcfd3db110354c9 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.concat | 1.10-bc.1 | sha256:6295e6458ea5a8ea2039e3e1b4efe2e9eeff7e112815c12c803e40821825e664 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.consensus | 1.10-bc.1 | sha256:4543124a445b2e4613854aaa1ff433f1ae561329e97e0d53bd3db0a707cd44f0 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.filter | 1.10-bc.1 | sha256:d84fe6bdf3ce23b0b9b7195dcadf5e924184523ca2a8b4a3f8d60374224aa4bc | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.index | 1.10-bc.1 | sha256:455542884849c1dcd9d141aa3ee8608a225fb625521c29a5fd21a2d56ad6584b | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.isec | 1.10-bc.1 | sha256:cee488961b6c950a1b38a4ee55703ec8bab6b25dfcca2e1e82ecb7f4f58402a0 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.merge | 1.10-bc.1 | sha256:00d13762e726ea1786b84a9d2d251a2416e2f90b834df684eaf71ce544916962 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.norm | 1.10-bc.1 | sha256:37a946ac7314eb3242ab14df09558edb4bf34d6f2b8697ce88488f2325cc2974 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.query | 1.10-bc.1 | sha256:41621318ebb4d54e995420fe93c2040c081736e14d414aa2f0ab4241c6bb03e2 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.sort | 1.10-bc.1 | sha256:f03ccd39b9736bc9cb43d33d08ddde110123164117a35fc734424927f0b4d558 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.stats | 1.10-bc.1 | sha256:16301be762dfd7dd70a92bff4e1d39b9e4211fe9427ca73e4c323a2b59e4f1f6 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bcftools.view | 1.10-bc.1 | sha256:f002562264770f5009ea20bc4ff4d79376c54d8000deb044032217bef065eca9 | - | sha256:f74816e132028b39a0562726e0cc5c15e3c2f0604408045d64432b4964bd8979 | sha256:ae6ca30d70c97f8e8adea1c3de6c2f4cd67be693231f62275676989ae1dd0d9c |
| bedtools.closest | 2.31.0-bc.1 | sha256:8c97d723ca04cef9ce3177ec49c7eeb37ddbd6231e424ccc9a398df4feb690c7 | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.complement | 2.31.0-bc.1 | sha256:11be087010e4634899e62e75daa57fc38fc6073b4c98f6bf2dd994bf9f433188 | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.coverage | 2.31.0-bc.1 | sha256:77f7d9e2c535b17bd3ecabc63adab73779481a032f740c59e71f6b78ebdf250e | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.flank | 2.31.0-bc.1 | sha256:a167332e4c26a138cd1a2aabc48fee894a7347da1024af7d8fcb11ab88a422fa | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.genomecov | 2.31.0-bc.1 | sha256:22043593b497dd1796e64532c894dbd60af55e6f554db33f9fbb668bbe8072cc | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.getfasta | 2.31.0-bc.1 | sha256:ce20de0ad50ac453d3c3ce9c0a3cda56b1b8d360c8abae2dda7a6b96662260da | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.intersect | 2.31.0-bc.1 | sha256:1229ea19b70bfed767fecfbf79a7981788db2314f9caacb1fa02a0821f90e314 | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.jaccard | 2.31.0-bc.1 | sha256:96eb284138936dfdfd09702b08ec11771ce271da0e41bcd101717fb38cda6e86 | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.merge | 2.31.0-bc.1 | sha256:0b074a994c60b6fb5f88fd9c123c4b71bfc32a78ef26c6d0a3e3f0fafa9d911f | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.slop | 2.31.0-bc.1 | sha256:b6cf3f08ec020e5bebfc08f5d5ff3b5bfde70b747a48f29d1de0e51a82232d27 | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.sort | 2.31.0-bc.1 | sha256:b82307defb69ba103b778b29a48dae1eedce38d5ee78e16a15b7d88540a0709f | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| bedtools.subtract | 2.31.0-bc.1 | sha256:0089c7d3ab5225d440023d6a6e2d815f7f6dae4c009fa7c5cc8ab6c9faff5a9f | - | sha256:a6ca8de0941937badf3b7f3a16498643465c7c0f8a24d38a15e829dd21f2f56d | sha256:d3c6c93819a02022c89a80a3b8938a823d294567386363428079a3c3ef964c19 |
| cgranges.bedcov | 0.1-bc.1 | sha256:c5e17b43cb72873b570477909bc9fb4dcac4629c02386cc91f7406af80bb9eaf | sha256:b9666b3b45629d57488c5de4f1acbc60d6224cd367703e465153543640c7da1a | sha256:037d88885bf427aeeb9a36f8e55de6cb8f3566762501dff7864b78edc632f96e | sha256:b0d5d845bf79d8b4ef20fdc410d7ca9250a3407d751c559726b140295fb94b74 |
| coreutils.basename | 9.12-bc.1 | sha256:17e4d530f174a3cd29a719b4a8eceeadb2a6591115f8c77a553fa2c253128298 | sha256:2e416ac15f0e063f9dbfb7635db5be9479a7c031f9a28969795fa4d52f88ba25 | sha256:54113a5b5b0d27229c5c1c7b6f9a9b28abbf00a653aa5db3e3ac77bb443ae650 | sha256:1ae38799540f6f6916d7a16bad511ea33ae1e16151eff1d1fe7db09520de95d0 |
| coreutils.cat | 9.12-bc.1 | sha256:9c91f56b24b1cf05bc369e81d835b71c4f243ec0842c643340772297794dd975 | sha256:bab7366276e8e2a44bfda2a946cdd142f856e18551389f9c4881bc343cce669f | sha256:8d2ea9751576604c20bedc1b8da1717439cc9c330e44745ae5112e315dfa740c | sha256:eda28f93567bb627c1db10b15885339681770603954ca074c44608387e1af7dc |
| coreutils.comm | 9.12-bc.1 | sha256:77e39eb005fdd63065379339e96be36aa5b58734063a183f8347cad02526e962 | sha256:a3d7a1ef8810978e8a4d795172fe126f18e8a1c584f23ac47f8a4ce2faddef0d | sha256:dee9e3f1d9725b5ead58d99295817c551108545b1fcc85f6754922625e3451a3 | sha256:96896780cba8cc1a6b023076f42fa536d32fad15b84c022cf720ac55ee547ed5 |
| coreutils.cut | 9.12-bc.1 | sha256:022c807011b57a18cb28ac61825a23eb996baf294275dd2b323ddaf5c5bf826f | sha256:e8127a3f0445d9e0c51a38b4e6a2b637b5ef9e3b54b2b0286644ee6414c9e7ba | sha256:ff54e52c68572cd5fb8755955cf49e4ba3bece68b19125207a8356c31e1be2c4 | sha256:d1b57ca7db7657dbdb9c2d10bb13bec35dafb5572d4601a8ca46716eb27915a1 |
| coreutils.dirname | 9.12-bc.1 | sha256:2ecf6d79cac08f88ed8bd68a8d846dd8c82422496ecbbb6cf2d1f45251fe5d3d | sha256:6f15b4236fddce8123a164891b2e85baa1510c00dbb4c0fd439de0581638b2e7 | sha256:59f20219153a45e928a7020b60e353304d38568169b073d02c371ca4bdc38c2e | sha256:6237853c7bc5a45ca5e8961a8f533ceb320625960b7601f55145a8cc400bded6 |
| coreutils.echo | 9.12-bc.1 | sha256:a50f90cfecd20126fb726722634e23a7015ebef0a950ffb8653643b88bc0d77a | sha256:241dd46fd33e5e44701c14cdc683781d5b1f40feeea7131760f15f5f20dcde8f | sha256:84fee27446678b3d87e7fe2789b8f29c1a42aa5fc9e82ddf94a758ec1db92bbd | sha256:b2cff2ac49e5b27da2cb1850fe1237a41e78c3d841313cb062a623d52ba8c838 |
| coreutils.fold | 9.12-bc.1 | sha256:354f4fed81b750cb32ada249320e1d6f6fa5f46034d30fbb0edebe253a6bde60 | sha256:0ce52cde8cfecf01b16947472b21507661cae255c441a8e5ab841fd4bf04a1ab | sha256:53769e179e51d175cbaafb4f0bbf4959419c4fbc41587473a9aa89cafe549680 | sha256:71d5b7c5058aaaac00eb8bc684d6d1d1ac469e9666f79628d68457fce89847e4 |
| coreutils.head | 9.12-bc.1 | sha256:872851c3fd4212f3231daa0379db7bd15f96d02dcdfaab7e0f3b9c868a20d0e6 | sha256:6b785f125c405d097b4d2fa1ecc0b8e5d3b91192f3e1c249f8d97fd22e629f9a | sha256:4465b56ec1dd5c02fbcb1562341b996fae5982632eea9b53e18f7cf28785a476 | sha256:7b0e956aead5203691e6b9865b75106c79bae0f81c5fcdabb63c53d1718133b6 |
| coreutils.join | 9.12-bc.1 | sha256:a1900db549f74ba70b0e83f010fbfc2cb172b9cb204ff0ee3512aeeb5cc30c8d | sha256:53834931b9938f0634963fe95a3da7253ab273dcbed9648616084ed735e2a715 | sha256:ba0ad330bd436aa818654c4faea4f90166b0e70dad00eff2cbe58637f79f49f6 | sha256:9e653ef93728b0b49ad745067d035bd092f84766eb54253768b3ab6838498963 |
| coreutils.paste | 9.12-bc.1 | sha256:f08fc6ee3b0df6fefa157affbadf0a6f9e01e0de8fe87eb10b73594b1caf5ce6 | sha256:adf43270c1481b82df58fb76d7eb810e364baf1c017fd2a02704dd2dc90abfb7 | sha256:9cb506f6cd5a2e632ff9abb032f5a8dd982274ce12db4a2e6b2fca73f3048fe8 | sha256:e92e6f469a9cbdf21c476dc6398744b8c9e0dba35f88b60e0fe4d6c4e7ffc4c4 |
| coreutils.seq | 9.12-bc.1 | sha256:67edf299c774c3b456cde8d9f91ce95d8f4ae12406709f56f069e9d9e4221a11 | sha256:894883ad5e6cd6f972633f48a7187c623c54735f3a81e96e1d1172b432d72c5a | sha256:0e2d30d31c0ab6a5b0d9f6258d442e3dfc0139dca15a70376dfda36a0ef4d9e4 | sha256:fe44451f57cb24f696ab6674b68cbb7c8c4d4655455d46586c1dadf505d2e76a |
| coreutils.shuf | 9.12-bc.1 | sha256:6d70bc066741708e4f1718c134222727b3088ceead580fa208fa15466f21ba20 | sha256:fa95a24b332c654df2ce788173fa1d711b302b345c747e9b8a28e70c3ef9663a | sha256:e5d1db3ee76ac3dafb57b64bbeb457176def9a20ab7cf362db5d394fcd2ba340 | sha256:26b17512afed2286b5da72491aa8efcd7ed29646f919b0b8547c162a02181cc7 |
| coreutils.sort | 9.12-bc.1 | sha256:ff826569354a2afcdad11766d21f19eb71afdefe3f26e1c8b70760019aedbe6b | sha256:d37c16e02f87a0bc9aa3619c09489bdc3d1612bdff3450ed3e4798c63c77c30f | sha256:3cd3e97df1e51b4439c5954d82c01c178229d167270fc909518324c7fbd1f85c | sha256:bc5f0372e038f90a564563e65788dd9fea7cc815c7246f01307a7870fd5346f5 |
| coreutils.tail | 9.12-bc.1 | sha256:e6583a44c48d6fdce28f4904d0398c22fba6cf5fc9994b54e93ea0ff5f8e8236 | sha256:a336f54f42409ec903b8d200a805b9ccd2a978861d613450ee8db0c967524f83 | sha256:b8d55f75a0b351478e10a51b90c503fdc8fff96f20711ee179a77e6b91400d57 | sha256:788a0ef42f1f8baa1ba7c941a3b2c61b75c595f7cabb90b0873c5dc40ee19441 |
| coreutils.tr | 9.12-bc.1 | sha256:19328f51e2981b5a10b212308ca8841302111cadcc9589ceb092d9ba743ab89a | sha256:4f02a94a0188db1872ed263f8d370803c2226a77fe1adea8d3ab731281803a2f | sha256:0e947d19af1ff8dfa1d7898ead79b69e0d57fae3dcc04560dd5adebb9862c2c6 | sha256:65a6147439f0cbad03f719997facae8bea30c327656449e022debd8683db44bc |
| coreutils.uniq | 9.12-bc.1 | sha256:7a5566e16182d843b0894fa0c693a3f0a9f4269af9947f4d98241fa230030493 | sha256:92f50856ed055faba34204384067303541dda4b9ae8a3009b9423592a727043f | sha256:c961f4318913eee1476da96bab85d6fda3b2f36725b94b04b7dacbea396c6676 | sha256:e4444dec57ba5ced30b2340d653f5436106adee2f4937fc61730e9949d834212 |
| coreutils.wc | 9.12-bc.1 | sha256:d47c37c4741e14ac95ffc5f5f5aaea451a4822d20972cdc534ac9d5e4d0fdd5a | sha256:53adc1e05bd9006ae483dca2ac836abdc096f07c99f9a11d33e03a15e1d0dc67 | sha256:a8de039a71e07c065b2437c872c3fba846f23869a50e5f5a54ef54db1a9ff960 | sha256:bb4c52e8ffa111420e32309b3e368c583cc2393e4de26f25a28f5f39d8ac5a71 |
| edlib.align | 1.2.7-bc.1 | sha256:16f91acb58dcb108c6285326b0318436e8dae54b3fc324a51a5278fa51f53ad4 | sha256:b93d8bb9aa6dbc6a5c1e6c095097994e4eb3f8fe7c971d813b0768c98773a7b2 | sha256:7b34a14a9b304de8bca9c4f4c895f0b35033a2cb23f0bf3f7e816bdf8b5b435c | sha256:422310c588c7874ffb11c501b5e2524eb0ead3d9993cbc4dc0dadfbb4048e74b |
| fastp.merge | 0.22.0-bc.1 | sha256:ca9f49bf732167c84e2fcbb1a5515b95ab5f77040112141e4b5216370f9d555e | sha256:85d57c59e9f6aa07bf383ade2ea86da3ca50b2ddf7f475186700170f966d8f4d | sha256:3674141eb93c8c01bd76adbfedd2d1bdefc749fc7275dead23bdacfdfa625ea6 | sha256:4cf9196d4610febf74e649af1aa8dda404ded8821267b9c09e7e30205e2d926c |
| fastp.pe.qc | 0.22.0-bc.1 | sha256:6f636e4efc8fa07c6262a85696f00f9a786c5ca7867f5e5cbebafc09afea703e | sha256:85d57c59e9f6aa07bf383ade2ea86da3ca50b2ddf7f475186700170f966d8f4d | sha256:3674141eb93c8c01bd76adbfedd2d1bdefc749fc7275dead23bdacfdfa625ea6 | sha256:4cf9196d4610febf74e649af1aa8dda404ded8821267b9c09e7e30205e2d926c |
| fastp.se.qc | 0.22.0-bc.1 | sha256:3b2fabd8056acceb9813b4b927b34756bbe858dde48dc88a18b8b3767821652f | sha256:85d57c59e9f6aa07bf383ade2ea86da3ca50b2ddf7f475186700170f966d8f4d | sha256:3674141eb93c8c01bd76adbfedd2d1bdefc749fc7275dead23bdacfdfa625ea6 | sha256:4cf9196d4610febf74e649af1aa8dda404ded8821267b9c09e7e30205e2d926c |
| fasttree.build | 2.2.0-bc.1 | sha256:8bda3537e3ddbe254e7ee21c549b26574a95c51a996ef35628328207866338fa | sha256:ed01df87ba514777f3704cdf1a1efad55be3c0036b40865a2e7edbd688d86ee9 | sha256:a37dd8fee6ef1463cb91302c836b7022a39fabc242c9f5f1146d56e5c13b8cf0 | sha256:5b511b83667498f6e6513210690a4d7a9242b45dbec2f52e059c1f353309e977 |
| fermilite.assemble | 0.1-bc.1 | sha256:94ae7ebcf219759e97a7684d577b9441d8d73145075d3f0212c5e2efb28e7e74 | sha256:ac26a4036f088f33002d1b3f50fab2d95df983b3b1ffb4d4d33bc93b69dc7fee | sha256:8086a408a21298cdd2efcd6cb4e141470041b4ada4104514bd212afd01819630 | sha256:6a164fc0b29e59d4b50f7e5f7217ee5ed31a66b28e3b7b18790fb642912850c5 |
| gawk.from.file | 5.4.1-bc.1 | sha256:1ac9134c936a44667da4edf65a9dfe4ca58391215f35d6841bf7b83b4321318b | sha256:3896daef9c1adee67dceb8de0d21b1ca6eb54b7f1c428adcbd2918705e5ab8cf | sha256:0d70dcd1be55f7360170fd7d002620da61675fd1f34f90d78bf381e3464181fb | sha256:84ea745385e0ef1964c7a177b7ee53dcb794ecc50666e5b613d4bb7b64943c03 |
| gawk.script | 5.4.1-bc.1 | sha256:cf82c1e5ba292804d345925be0655741e1ac42c721e6f69cfeba91f289482d1a | sha256:3896daef9c1adee67dceb8de0d21b1ca6eb54b7f1c428adcbd2918705e5ab8cf | sha256:0d70dcd1be55f7360170fd7d002620da61675fd1f34f90d78bf381e3464181fb | sha256:84ea745385e0ef1964c7a177b7ee53dcb794ecc50666e5b613d4bb7b64943c03 |
| gffread.convert | 0.12.7-bc.1 | sha256:a3339116d88f382a83168c6d4f9f51791bfb0263c2e090a81a0de4659fa17bd9 | sha256:4553d769ee5256c1cfe7bc580442faf2db08b3fc300ce9c2ba53e506fe2d804c | sha256:fbceb8c378c0eefd648f4cc418eedccab2641d01e39265a64b002ccefcc41df3 | sha256:70226c09da5115925c20f2b6206031eb21f41bfc72a513b340421f7f9da0e284 |
| gffread.extract.cds | 0.12.7-bc.1 | sha256:cb1a57b0cfa8a2ece77f1fb42a7cedbad80b30b3c4a25e6a48db2f79923bc8ac | sha256:4553d769ee5256c1cfe7bc580442faf2db08b3fc300ce9c2ba53e506fe2d804c | sha256:fbceb8c378c0eefd648f4cc418eedccab2641d01e39265a64b002ccefcc41df3 | sha256:70226c09da5115925c20f2b6206031eb21f41bfc72a513b340421f7f9da0e284 |
| gffread.extract.exons | 0.12.7-bc.1 | sha256:1a683c498f23b86953f8d16a59ac8ce721e5d41c3ecebadf51149787c06a1afe | sha256:4553d769ee5256c1cfe7bc580442faf2db08b3fc300ce9c2ba53e506fe2d804c | sha256:fbceb8c378c0eefd648f4cc418eedccab2641d01e39265a64b002ccefcc41df3 | sha256:70226c09da5115925c20f2b6206031eb21f41bfc72a513b340421f7f9da0e284 |
| gffread.extract.protein | 0.12.7-bc.1 | sha256:c2754fd5b3ea58c8b0141d4287a92cc54cf272faee6e834598198f47d4bba694 | sha256:4553d769ee5256c1cfe7bc580442faf2db08b3fc300ce9c2ba53e506fe2d804c | sha256:fbceb8c378c0eefd648f4cc418eedccab2641d01e39265a64b002ccefcc41df3 | sha256:70226c09da5115925c20f2b6206031eb21f41bfc72a513b340421f7f9da0e284 |
| grep | 3.12-bc.1 | sha256:b94a3946754a14b0d69dc086b5a50a2960bdd1e489cd184edad94c51c5ed799e | sha256:77c9760e540b01ad1141e7e6e298de7dfb82cab47092bff019a9b06d00b6f84c | sha256:59d31ed18f94a04ba81af4b04776bb5b9730d785577c61896dac5cb0e679087f | sha256:59268e0b4afae25b419ee11918d61d19727aa1013cd4d863566a68851c4e52e8 |
| gto.amino.acid.from.fasta | 1.6.3-bc.1 | sha256:c2796f47cf2c4ffd95bb3119a2cdcc62ad69b3487c99141a9e1926cc7744c2bd | sha256:aaa4cdbe4cf4a5fb2f92534c6d953368d6f09d3b802926bb6c64056b7913af01 | sha256:b79ec5c4a67a35b2bbcf306e8edd7da14d636e804386290fe10f5f6ab6a5d4d2 | sha256:7d02d81d153d1882118e866d838089d9caa363187e2e4391f69884d7c22d49be |
| gto.amino.acid.from.fastq | 1.6.3-bc.1 | sha256:5ac05bc903805d77dde5530e9b591d6b27d0180fd1ba9fe20079b2110e4141b3 | sha256:26241a290f30daee02a7d752f099797fe19d7eef87b934f242de9da507181b22 | sha256:a1df7d803a73c89fb8eda3347b714450f34f0a8da4484d62bf35ee3d78d90094 | sha256:8675fced92051149089bab47c36d1f4696c42d218c5b02d799420c8806c33cc3 |
| gto.amino.acid.from.seq | 1.6.3-bc.1 | sha256:51b05bdea5ef8d419c17cc96546974f425e16e1239572ce70f5c60f093da5ba7 | sha256:11e158376c4091c31f7c601e0cf64deaea58a6bd5e44d863527e9e1d514287ff | sha256:166c339e6efa24d11eded87938d668d52863c706033f7f318857c253bfa49e8f | sha256:89aed1a00455b5e17179e1039634d13fa1ffc2cf812a481afc24fd93e7665cc6 |
| gto.amino.acid.to.group | 1.6.3-bc.1 | sha256:47cb8bc6b1e95b0357d56bdf3dd9a1099fb1ebec1695d5df75ed542887659db0 | sha256:6d3d2462e801048753d858589a79b6c0b2bfc5fe573c7af67a47279ea67b06ba | sha256:d33914916f5a9b2e2400f25f0443002ee24b74bdc04f5cf6bcc54e641131fd2f | sha256:4b21185be9feb04848eceab329f9016caf5c5001e22f416be0454602fc441885 |
| gto.amino.acid.to.pseudo.dna | 1.6.3-bc.1 | sha256:5d091864e912502b126b92bc29013ff767eeb6d07fdd4203ded43117ea0f5539 | sha256:32e53ad6b676d454c7e4747668976ab00fbc45288f3454e47969526f16a6ae9d | sha256:2720c6245aff4990854572d125958091e58e277659e3fd13e205fb80878bc9b1 | sha256:85f6de8ec67930087eec513329bcad1844c3fb00746563ebc0464c61578b3873 |
| gto.brute.force.string | 1.6.3-bc.1 | sha256:126e3021dc64628eeff51cba88de49b3b29340e51d2f696f3376ca12b53d51ce | sha256:66ba9df6f7b6644718bee579b0d972da33ef77a911f5693d5e02be925850bd59 | sha256:64f937f6ec7a4d3ecdfb38efd6f06ae91fa25f2bd1acca08f2be69267b3af945 | sha256:1266fbbb7b65dd7f2e6f0c94efb3ef3bd74b6f00e4211ce69972877585ac9b81 |
| gto.char.to.line | 1.6.3-bc.1 | sha256:6bc1c18cacfad611de544e5c403375117980909dc19170ecc9031529a116eded | sha256:b71a520d0f232d86c269dcbe5912ce86cd9c5cbc2c53e6ffa662022e76b45344 | sha256:3138bfbb0c4233250fd59caf2e32919dcecc36ea17e56546258270e872c5ac60 | sha256:af5dbb182ea5cef73ed4b3c659fe65b37bee8c725a6b9ff4f89a1790ec17e15c |
| gto.fasta.complement | 1.6.3-bc.1 | sha256:286adedf193e2e009a15b10135e99176a7b9722871eee8695a20b566383e052a | sha256:46143cc07efa9df04ac62b7eb937412d7801bf41cc5c5d19013f53b621723a22 | sha256:461cc601896702875931265b104c5a7cad0195ca05b43c9e3d9bcecfc61c7b58 | sha256:15cba0739888b8a75c119ea55b67dc94948950d1ffca1612ae7202c915a1a23e |
| gto.fasta.extract | 1.6.3-bc.1 | sha256:fdcc0505f7891c96a322039961000c1e2c2c02124160425c96bc443231d46879 | sha256:0f848d2fdb561bec727188e89a16a618c8b8094cae558de15ab97d3095e1e1a5 | sha256:f1e18dd532e7af161dcd3c625ef6f80d721b3f8793ca423454578a20f915b47d | sha256:58dded29d28dddf792e8c290d9d11559b9e576206abe3bcd86129b484095f625 |
| gto.fasta.extract.by.read | 1.6.3-bc.1 | sha256:398081aba2e31beeeb598c7531d004c31a353a5a0cb179f9f8b6b2ecb8b1db12 | sha256:4585251d2c8f0ec7754174bf47cef85582671ceb2b403369d01a648440b9ae64 | sha256:4fd4a02994c98af15304b30fe72d1d2b2493616118931a557597e8ad655109d4 | sha256:8a4fec0321d32870b8a5486d04eef1a6ab8fac2c8c224c0c25a15a0f90ef154e |
| gto.fasta.extract.pattern.coords | 1.6.3-bc.1 | sha256:9da48ecaa7d7bc44ae095655813f5a8a18682ddc0223464a7d43f4558a4a8a3e | sha256:71a5c3d26b87e497ef93061572ad857e3edac4c0ec37fe4db85a18ee9cf5f285 | sha256:3dd709b6a305bb66538d22c4d5c5c1808df969554f15ff49a66e88fe6be490f6 | sha256:60edd16528a70df11fd6e3ed180ef952249cd2970bdcade3c4e0c188211b0f32 |
| gto.fasta.extract.read.by.pattern | 1.6.3-bc.1 | sha256:c2175112a617557925c6185c26760b2cf6f3cb992c0f12848f96c318cfa7b26d | sha256:7f9362c37f687374c5b743786aa564e7ebb48cbc5ee04c3dcf8fc217a96531d7 | sha256:b0a0ce7118e6aeaf58c756df42c891a540f12497812d0603397516d6570b07ce | sha256:67ea1413b2d9016e3e0ef4ea53d8ef07e9be6b9a5ba5ec28723e44c817de6c02 |
| gto.fasta.find.n.pos | 1.6.3-bc.1 | sha256:930ec1e82f538517fe40b8f4357a6956fac0fec89cec713c40c89090b792b8bd | sha256:916df421cf53d0cf233936e3b357b2414954c4ae6d269c72d20bc30dc37f6fe1 | sha256:eadc72ecaf38e4ea0bcbd31b5e89548472a54987e00edfa1fd23ea75b4bdb7eb | sha256:ba3bb3df47264c180096fca2a49133dccd6533af87499bee3b4301a42f176e69 |
| gto.fasta.from.seq | 1.6.3-bc.1 | sha256:cc516eb5ba746cba7f095b10abc0bcd2b4f62753f2b4fdcfed3caef817e04eb4 | sha256:c6645752863070538bf8c783f721482ac3ea728315a9fed228f0c88b0b4dd583 | sha256:dc60225c9890f7f41e926f036f8d6a39363420bf2e34614a21624b150e481d6e | sha256:05f4c61460a023b31748de2633976cd97e6f65d6e81953f431818c6fae8b5b95 |
| gto.fasta.info | 1.6.3-bc.1 | sha256:bbd8e798499450f74466d18cf6a5b71e6e328b70d5f9d0d6e4094fc6f2828005 | sha256:3104dfef06451e0f8f6ce5798ac9dc6bde782c1122f8bc6889b29de5a6ecae5c | sha256:6c46a48102107b2589433a61a7d6ba51bb6567c96c757c0a9589fab59add6103 | sha256:3601e787739ab73e4f0be8bc1e314e477c30f57979676389d23fd9d2d075ef98 |
| gto.fasta.mutate | 1.6.3-bc.1 | sha256:c928da76578ed60a57b00e6d2be3c7a5e84e05cb85235776ba3b7f0d29f4207a | sha256:6a6be6a4316fc64b01af6ac2c049c4a859e1a060b5c2b572e2219e78a114e8f0 | sha256:5b3be3c08ff5e64a161e20699238b30564a827e9d7d0b0f42cc1e3a82ff6f19f | sha256:b50ea61488838c2e524a38b14ebc5d79c1ca9579e30757b0e4cbe26a38f9c399 |
| gto.fasta.rand.extra.chars | 1.6.3-bc.1 | sha256:e6a961be95623f8910a3b83db1b0d041304aa6b288b760d052d7aaca001454e0 | sha256:7c66e2714ca5689d692c5eda08df3438746a41c765820a6e6d18af339e244169 | sha256:14c4d0a12742f5092ccbb94a8d64d236a88ed6518aeac468e4a3e0008597cf02 | sha256:e17a40d7179920c47513957591a26e7d61c1078564357131133880e6bb56fea2 |
| gto.fasta.rename.human.headers | 1.6.3-bc.1 | sha256:6b1e61457de620ad5c261ef840a81da2efd74c59fce3dbe22ac7c9a7143c0206 | sha256:2a04f2a229751456819382be57a35dad1642f3c27a6a6af2f8207106c30d1d72 | sha256:a01e3128939ef17f87af2faab8065f5eb7816e565ebc9688744b9a181d41090f | sha256:f49ca8db090238b5fd5284036fc4d4af8b769a938e8735db7fb912f459954404 |
| gto.fasta.reverse | 1.6.3-bc.1 | sha256:df57184d4acc94d439200918b19f0c1bf58ce61dea39bb5011093bfb227c7d40 | sha256:21e0b8cd32fe7caafef4dc07a8f6ecb4fc9185537b34bc666ca3a1b3ad508f84 | sha256:f1a35950c9775ffd95dc539fc3ddade4211853060864d3322717c7670db63d9f | sha256:409f9a61fc783438d5bbb74905cbb2a0a202f5b750e5cd6386e7cc368ed65236 |
| gto.fasta.split.streams | 1.6.3-bc.1 | sha256:68ab3957f49c300c8246a0bcd787c89f853d5bbcb4f22916b5a0337dd06a089f | sha256:921016efd9e3552ebf45c83affa61d7e97148d9b1080959ab0c031bdb8117def | sha256:f49b084ffe693e1d41c04f49b72385b72a7a8a0bd0d1d58c3cbf9c874782a20e | sha256:225d04744e6a63b001c61b2d90a6d36942746c45bdc01cdd3bbf533dbb690591 |
| gto.fasta.to.seq | 1.6.3-bc.1 | sha256:4ca0f9dedf605295ad97dbfa50fb47355509bd06e03c2d61bd7de8c9439b2937 | sha256:9ffefe34bfe6e0f007550adb01e56ba4ce2c92b2dc4dc302e803af87de1b15c0 | sha256:d813ed8d8bb642da5cec9cc126f69974c3970a97bab8e2a8976bbf6e2d1adefe | sha256:39d38dad8ba86817f2101622739e7d4b40430a425163477db6b70c248eed87a0 |
| gto.fastq.complement | 1.6.3-bc.1 | sha256:9aad8ea888b120a79f0cedc3bea0e89974715fcd35670a89a93fecacda00f1b7 | sha256:ebf4927cbef5d1b1e620f71ce6711bfc3c16d3d71a01f2e037d2adfcacb6f8a9 | sha256:1b954713aca423136b86ae8004bf60d4b3795382e229281a3422f0d24de50653 | sha256:e09a22c63646e895b2ee8d8d014abf7f7266ae464479943a8b8c3cab5f6a4c9c |
| gto.fastq.cut | 1.6.3-bc.1 | sha256:abe12554feb8f77b5a105bdc2d9d5b29672eab7f45bec4ee74357fe392400a30 | sha256:0e9883288b23bdf88e232df7f39404dec376196475bc5130ed0fcb13855d99c9 | sha256:74dbde019d33ca8117a1737ff99a4f1460c48cb0088878b117d6b39a53a3eccb | sha256:1b00df9a812119cc11c67515b5cd050b90cbe6461c6374fd07c428e2f1e4bc22 |
| gto.fastq.exclude.n | 1.6.3-bc.1 | sha256:3e2fc69d7bf3b7208007a90766d6605c188c6ed2fabb52969138583ff4db5f7c | sha256:610596d6f633939854446d9caf621d3088a4c631f16b352b19387501ef8879af | sha256:ad19751e81ae495b86e2f0773b0801243e65d0925d26eea2b4699b210468be69 | sha256:e738611236ffe1a0caba77a33c042452c94a5877c8c4ef7c58667ed842221b52 |
| gto.fastq.extract.quality.scores | 1.6.3-bc.1 | sha256:fb1be97c7a38b62ccfa564d828e181cde879f2dd41d5753e303627d6c3a3a056 | sha256:e704686894a22e42bf70a05a1c6e272e1aa35dc082b48d2a27191762e8b51ecc | sha256:c35496b80e1592abcb4f08e5ddc24a97089a87ab13aab5371e9db4735f3f86e9 | sha256:422c19a0a9e76f5e1d228fa7a5ea42f2ffad12d10b4d4959ccc78f6025897b71 |
| gto.fastq.from.seq | 1.6.3-bc.1 | sha256:5734ea738b3a98f7024477617d1a91199652df473391fd0c95bb41da9d42e0af | sha256:9f7e7d68b02f4236e37eff01f4348031a71f1e5b08978d18925fa82234e54f65 | sha256:4ccdf5c356d5dc937dae98c395f65be5b1d2b4c1a54216367b3e6b8cf25432dd | sha256:c5bb8f1f0719fbec238f2e98cd859146d9e557b9f0e046eec9a1e7275fa4e2b2 |
| gto.fastq.info | 1.6.3-bc.1 | sha256:fcc6bf0dceec8873e9b028cf74a7b847fdf9245f72ac55952de3722d2c8d870a | sha256:91c5f63d0eab2a2676cbd79ef34823d86594487acf33a134676d70da3ad1deb2 | sha256:034b4f0296607c3e4ab26e715c9d2f8054d3952c9bc5b0aa37b24e05d142567a | sha256:2532fc5a456ecdfca97a60ef4455c7ce6a513deee338dfb1aa9f62d10646ff04 |
| gto.fastq.maximum.read.size | 1.6.3-bc.1 | sha256:23d97a8d0418dccb028a8aec33c91c758c688fb24dbd743afc54395b57573562 | sha256:13f6bb8891232a8b4bdac55fadd1faa58fad29c3c55094da443dad2379d74c01 | sha256:cf62afdf0e2344a0083f92cc0988a1c521c4a33119cdf83a82b09c4919d9ea8f | sha256:cfbab502d6ae6aa75a9ae8aaba3117bf81103be0cd74ddb81347ea7c37ebdf83 |
| gto.fastq.minimum.quality.score | 1.6.3-bc.1 | sha256:9e3bc4c317a54dac4b327c3fd4b9a60e6a1b1e15f2050eb85363861281bdc797 | sha256:654c4bc0fe7c7e4606cbe7b76ba76dd33d84b58deabeb175e5462f1b158bc95d | sha256:ee77166d2f8a4771278a80c5e93093464397683678d226c2e24fd95204518c08 | sha256:b024f6123379ebbe93f74661951b31a7de1a5936b90c0c42a8700859d5337525 |
| gto.fastq.minimum.read.size | 1.6.3-bc.1 | sha256:2fee067c3746978e1fa167cf6504491187f3a69f51c108370048ec4e6cbbc246 | sha256:bb75e4b62573b7b886e2872d844143865bc62feffdcd442b7bd3b8b1d8158ee3 | sha256:bda8ed04c285143dafa36f84972a3ad052578ac2b30e3860561d26ecb1abbfe8 | sha256:e471aa602eaefc76d2aef282c529a9a7394704fd3123d0c8986e248252791fd4 |
| gto.fastq.mutate | 1.6.3-bc.1 | sha256:3a00db9a59f10010e5aa55adb5aaddd35bf5eeda0f8f5822f07515a6193a54ea | sha256:f8d3ddc595772068613468baf2abf5794f064b421d2c3c4ecba0e2c1c511828d | sha256:1682577ac2d237debd5f637bdd3dab80cf2b8b87732ffb4e0b4f1328682658ee | sha256:5d9c0b279635a8f90660f7444603bc1ad5348d16c81f322de9e77f2e1c643676 |
| gto.fastq.quality.score.info | 1.6.3-bc.1 | sha256:7c723e470d49e01c09a53200a381199780f88a6063ab9757d6ab5a21611ff0e9 | sha256:d8f223ca1dbf451899a30d7ef30ca800fd948d0e2d8cc05d2e09d32bd448c6d1 | sha256:ee3a35215eb7af5f6525e050fdac154402685a456489618fe28f559bdc15a082 | sha256:19781064bc4082af4c07aae5237e5ce77d1a3e25abe0cf9048a5aee25ec537e4 |
| gto.fastq.quality.score.max | 1.6.3-bc.1 | sha256:1a936ec6dc790deb420148ca92ca70cd14ca3144f47f4619948b639ec3f27ea8 | sha256:38e755988fe3785481fba633b88b753e158469e9763bd4a88b6ed98475538814 | sha256:72238c65b1c28d92ba510a2f7804d6cc55a9411b9b2481c9804f79bbe266d84d | sha256:53fd2a0943d33f6729652711a63ceff074cceb43cd5b1bd0356f72b8f39af522 |
| gto.fastq.quality.score.min | 1.6.3-bc.1 | sha256:99912673605bfe215fe05caf5e13033f844a7d3dc22ca0bbe5ea6ecbcaf0fde0 | sha256:309852732e198a3c0a0a3e401ecf8118416aa6dedc0d0203cce1143b1715d343 | sha256:8bf49be9983481339e2ed0c255540b5265288bf92a7ad2f280cdfa7f1244a75f | sha256:4ac063c4489cbe2bcdc170b4abef31a0f84345cf29efa6b351a98b440dc9bd86 |
| gto.fastq.rand.extra.chars | 1.6.3-bc.1 | sha256:d6e0e8afaaa134bc1bfd0231e6da75cdaf38f5f99bc16a482bc9cdcb9e52d4f0 | sha256:221ef07315080894f4d7628d6025e12f078d865716773f229dacfc15edc3ff33 | sha256:dfd77aedf81229368e4269ce4cf0977719176c8283376fedf59500fcc004dd1f | sha256:b563cfaf7402d8acd263f4b373f6f380b3c894bca043b906dc64395ef9902901 |
| gto.fastq.reverse | 1.6.3-bc.1 | sha256:3d356c316cb49876b4533aa8127a202cf43f5a928df0e975f1ee748d93e9f369 | sha256:dccf75ad908cbf43ef90af9835baef15c28f36502dcc8f71ae456015990d039e | sha256:d6c83265739548901599661db6f15c115dd33c2475210c4f59a71edf2aa4bf42 | sha256:a80ce64dab6e6b2d35bfb026f4e0626730eb50c62584fb18822523fcb9217272 |
| gto.fastq.to.fasta | 1.6.3-bc.1 | sha256:f3ae167a74549da2893f59b6a62249302db749ee780a418bbfb543ff3edda114 | sha256:ef403b08ea7970c37bd18356cdb45d7eb7af7378baa03dd9ae5596c01484613e | sha256:62591f9afebe1711b9ef4a126c2429fce291c62f21335cd3ef87515a1f946d87 | sha256:c2e3268c8d19ed3e43eeff8578e5cdb5578618369d1efc40bdac05c2a947cf85 |
| gto.fastq.to.mfasta | 1.6.3-bc.1 | sha256:32a2800b0ee3e3ede55bc65d52bbb9722bfe2b7d8c260811e531d9fe234e45e0 | sha256:0c4c9f845b823f3883e2816fa6fd04fdbcd345af02a99dfd2fe130b256dfc2b1 | sha256:12b733ac74f47438a7947287ee106a9c37f34dbbca17926cb356d5c2bc47bd73 | sha256:25e969dd1898fee3a2138356e70c736e06e9cc288514647bb3c10c763aa5a5dc |
| gto.filter | 1.6.3-bc.1 | sha256:ffcb05e3d5f10404d4b1f72a49d7f384edd42e56ba26895f4d4113eeaaa1a06c | sha256:3485a32f68584ef4a2faef11c153c68ed215765f6d0d2df77fd4bc26e5838c1a | sha256:48085dad602283a252a2ab6bced192c1c13ca7bfbab3d81fe14309f403cb7970 | sha256:fa288c0e41399410a155eea50098d3de3ec3eb1c47eef31e5c1ff4af68fe9659 |
| gto.genomic.complement | 1.6.3-bc.1 | sha256:3b60b19699dfcef62c0d1735bb7be6e431acf98219f58f2534772c4cde8e8f77 | sha256:7921ad1e09c1ee777070052c7faa7e6b2b1dfe37137caef56e000609a85de6b9 | sha256:0eddf27ceaabc2b6ca74e13c0f7e7f17cd5ce5e667909c2fc9fdff5c5d94d5bb | sha256:deee33bada8932f6c2170c710a719179f36fb759435332a5a3f458ac2b5e9455 |
| gto.genomic.count.bases | 1.6.3-bc.1 | sha256:72d05244a8b2664d9b55a77f19cc4080081feb9e5109d90656f81abeb20a504f | sha256:2b6100573df065cd7c30c79b78c2cfe64ea6739af89c4ac30f44ddc7d266db57 | sha256:c39c8eb606a9cc77a3ee76b7c330fcb7791231a92104fbc2d53b52a23936a7fb | sha256:3b0874dbafb41c6da95273c86fbc309dd6ae59906d12dba61f465f652b83054a |
| gto.genomic.dna.mutate | 1.6.3-bc.1 | sha256:98972908f43ed3306186f8eed5cef6f8ecdf154332e488a8df6194abaccf10e3 | sha256:7569c51b304bb80d3296c778ef3ef7e3de9333f93886707f4bc8eca82b686ea0 | sha256:286e67e4bf08a8cb17aabd7221319390eee0c90fbd0347af53658e557a25604f | sha256:f08c9f8b50080e0a4a9b73e2f6d934fc04a68f465de34db898ae326a9dd5ae5a |
| gto.genomic.extract | 1.6.3-bc.1 | sha256:c822c69c61d0010078bfe4970f2773eaef3fe8b58ee2dae1d388de1a95867793 | sha256:2535687973d75237bbe0635d97304cbfcb201638f8427d77b3c77a9d4d425b9d | sha256:501430657219254d8f6c3694b7e0ccac5532764471fbdcced5c056e17722070e | sha256:87f1a875cea00a08a2c78baf627e65f9fa765e606cd8303359d058318824aadf |
| gto.genomic.gen.random.dna | 1.6.3-bc.1 | sha256:446a57f9fc4d57ad131573c80e34ba7bf2dee1ccef325b68b856299fdf7df11b | sha256:23894a4ab40cca5d8d571db284204dd0113f0e0e2285d74cb8c1bc5e99e438ed | sha256:cd8bb42a17ab4936e76b04196727383587a327da903bd302094e7f258670dd73 | sha256:9377b350e7cd8f2544c27177fc46361ba34aa45ab5cf10c1b764f1f9065c0523 |
| gto.genomic.rand.seq.extra.chars | 1.6.3-bc.1 | sha256:f1d8258c95f0c324f16cf9d93cbf8ffaabbbd49c942219fc64a196bb55306eb5 | sha256:b05e2d006ff722c00338c24680d689aa7caf3e9d777ca1af1c33b6582935b0ac | sha256:084eb3120e8f32b97ba41b88c4f52137ff9b33d8a58bd48253f6ca2c09241520 | sha256:7e0cf2ae55f02ae05551e288c81019756b2a04bf36bcebb8cc45af5dfa8ddafa |
| gto.genomic.reverse | 1.6.3-bc.1 | sha256:398181e2209821b3b63ba8617cbe67ff2e339471a6c7eaa280381354372de361 | sha256:3f6c9367096bb7064d2f25b5bcbf8a76aae19c59e7d846ccb61c38f9704ce2d1 | sha256:4ead9a6aae876c29acb4a06af05faeaa8e22a3a765363bfcdad69d1f03188355 | sha256:1096baf400b4d5fc93b52537622caa0fe0a1addd385c8a47a4593c15c3d79e8d |
| gto.info | 1.6.3-bc.1 | sha256:d51dfe572c0a74581fdc454f18993accef8163e32093c6ef280800ede57ec6ec | sha256:43842e5ed266fc00246dd3f6510c296043a68b4aea5ef5465e0d89d810ab6352 | sha256:e215e4177fe08ff8951b090113a21b9d089b76c74784885e1af6b8cb4e57cc28 | sha256:10739fea7ebf76009197ffb3a0649454c6dd97161d6376de99959fc268dba935 |
| gto.lower.bound | 1.6.3-bc.1 | sha256:d8001add7e483755941ae226feb3fd86b63dc2ccac13cda21445e13ba8b46ade | sha256:1aa725ed11e1244e01c3d09b8a5eef442b3b634bbca4f752b4992c12d77626ad | sha256:a967baaf701f139af50126a5ff4396a09f4f5e1a6c35498c0d09fdfba6514e52 | sha256:e689e841880b7a6e122ab775147747c7026dab9c62a2c51a9a9ca7177a6bcace |
| gto.max | 1.6.3-bc.1 | sha256:3378d9563285a9d7db12161f753d20ed31511e0e2d358a041698d18ce273e879 | sha256:110a9a9853f424b7dc66cf4aa89adadf146a70b11324c41499fb10d553990aff | sha256:b6a0e15dd134798b9d85e82e8ed77873012847f5227188a7fa90c3299d86ef52 | sha256:af1ac054f9d8d5c018664a31a6f09fe675ae0f82696fe9f7ce53a8c9565648ab |
| gto.min | 1.6.3-bc.1 | sha256:8b683ed08f1f7244424e6fedcf1d84f92a6f74b2a721cfdadaaa94cea87f75a2 | sha256:ffe4edb2f5c2037142363e297bf08c207da15106948bb375023ac6ed8798e69b | sha256:399727a021922d23d4813c7aeaa36ebc39788ad102b7e358a009be790d5fad16 | sha256:2504e7aa8b71bb4cd8b6f7bc966731bd82d6db207889e1b12373fce81a186d20 |
| gto.new.line.on.new.x | 1.6.3-bc.1 | sha256:6f3570fdcbfba616b4fe8bb2ee24276d394bd69dcc382b2311bf07b15b591645 | sha256:9188d7ff0467583710b8efe47e91636aef29a6d913f126c7ad3bc10b6d70c0f0 | sha256:709a6b68f12eab2e6c6910b9b5ef01c6b80a9bdacc2b882c271b1abdfd041e77 | sha256:3bf0e164986a58943d7252d82b40c5950a55b727786638ebc1da9472e30ba493 |
| gto.permute.by.blocks | 1.6.3-bc.1 | sha256:0e0ce53f44459b7f1e006c858335d415af793edef2c61be9589182c50393c557 | sha256:3ff20b29a0d351afefe3f0c7393d13dc85eb822f4ed9330cca028c29ad689a23 | sha256:8ba026c58d57b513737b4200aa9b61428872b3aaf7b3559698b3154ed174e8cd | sha256:9fb3a3218833b4a2853f53bb92c8d4db88cf27e3bb3b874fe752a6f3a059ba59 |
| gto.real.to.binary.with.threshold | 1.6.3-bc.1 | sha256:05700f089ffd7f183f132be6c38348a02e4a32ad663e5fdd49dfedeab12b4c84 | sha256:306a3d4a5de7b95c3967b853c034bb40c00203b76bb459c3d5b96e2c6bbf3e51 | sha256:008686d695db723961ca009fd8c0f2e69466659bc94c74e12bdd0da7f54bb1fc | sha256:aa4f48b563031b41b6e9b7dae853fe144dfda7d272d164168dce27d3a6e74e87 |
| gto.segment | 1.6.3-bc.1 | sha256:9569eee8b27c984acd8170b978c8b905aab13d30da4bddb5372775cf989b226e | sha256:0321e27870b7051062da0044405ffff7e9542f1b8fb6c315b0f0939d387d5140 | sha256:626a7eddb6bc4795f9ef567d5e53c6dbfe906154e03ce57aa4c45ced926a8e2b | sha256:c744631dc5b1ca000b460804773f59cdb5cccf95736a680c3d3ec8f44d765995 |
| gto.sum | 1.6.3-bc.1 | sha256:38e95f22992220bee7c91765a6a565fd8d47bb7e7d8a4cd738ff81ac5f3322db | sha256:9940db3e49695e99ba3d6d70069747d3ecee393ee0d39ede076a72c1a7fced01 | sha256:ed32fa1caf79a88f26395655a4a6ad56bd04e1f8cf3a966bb2f9660c9ec23c73 | sha256:e7a00baacdef47fdcc60e5002c7403495dd961f05e63f5a230027bebd4677cdd |
| gto.upper.bound | 1.6.3-bc.1 | sha256:4031ac88d1d29c28041ffaad51fb6c7d2c0993d8fbddea5e2074203335dbe3ed | sha256:56cdd685fae2e2a3dbb5d1cbc1eb923e53b3f6171d5ced34d8723a1f7e8c73f6 | sha256:ef39396d407f86961b5822f161fc7a04ada2a11bc7f7a37078e2c7de5042675a | sha256:0de01d776e20c82c0e850d47d5bbe5b93584bb0db5e6114f1192f969bb7aea5d |
| gto.word.search | 1.6.3-bc.1 | sha256:a30d954e01e0275acad39cf541047bd608488cde684152a0ed7ec59ff553480a | sha256:712124a3fa8c34fa6c19ac5ef0de2c7f21326814cda72a21b395a3fa9b7bfa59 | sha256:6838d72ec6db5de42fd60ad6c734bd1f89d89ba1c05cd2421442f8dfa5ef5423 | sha256:a304fda6d0b1585fd6c005a98d2daf33676c2f8f2b5213bfa048962e73a31ce0 |
| ivar.consensus | 1.4.4-bc.1 | sha256:a4d918413060a7d8a54dd6929623fe6c51d60ff67171dcf70645490626c5241d | sha256:535706369be0add1d6ee6ffdd1987ee2e3227eaeae8ccc564f32858708510860 | sha256:46da0c6ff9b3ec30d2e510189feec2455c2bd73e250051bb2081b8ad5cfbc9bf | sha256:fa9bd573337129d76375fd91e9a06cd13379dd1ca025816ad300e453b8cfe925 |
| ivar.filtervariants | 1.4.4-bc.1 | sha256:bd8af5b9df913c291c8d7176fe7e2a378996341c76d5f408f6ea0f5bb65a053d | sha256:535706369be0add1d6ee6ffdd1987ee2e3227eaeae8ccc564f32858708510860 | sha256:46da0c6ff9b3ec30d2e510189feec2455c2bd73e250051bb2081b8ad5cfbc9bf | sha256:fa9bd573337129d76375fd91e9a06cd13379dd1ca025816ad300e453b8cfe925 |
| ivar.getmasked | 1.4.4-bc.1 | sha256:f1004af0fce56b49ddb6f8772cde19b71afc812627d546d855a08d44df4f70aa | sha256:535706369be0add1d6ee6ffdd1987ee2e3227eaeae8ccc564f32858708510860 | sha256:46da0c6ff9b3ec30d2e510189feec2455c2bd73e250051bb2081b8ad5cfbc9bf | sha256:fa9bd573337129d76375fd91e9a06cd13379dd1ca025816ad300e453b8cfe925 |
| ivar.removereads | 1.4.4-bc.1 | sha256:6bd37463f3a4ba1c4dffa5f46b29517ffea762d5f91cd8bf0beeba84f03f5afe | sha256:535706369be0add1d6ee6ffdd1987ee2e3227eaeae8ccc564f32858708510860 | sha256:46da0c6ff9b3ec30d2e510189feec2455c2bd73e250051bb2081b8ad5cfbc9bf | sha256:fa9bd573337129d76375fd91e9a06cd13379dd1ca025816ad300e453b8cfe925 |
| ivar.trim | 1.4.4-bc.1 | sha256:ca253dd704dc8231e14f7f5deffa6e8fea336782f67f639a6bf2ad8015e053d1 | sha256:535706369be0add1d6ee6ffdd1987ee2e3227eaeae8ccc564f32858708510860 | sha256:46da0c6ff9b3ec30d2e510189feec2455c2bd73e250051bb2081b8ad5cfbc9bf | sha256:fa9bd573337129d76375fd91e9a06cd13379dd1ca025816ad300e453b8cfe925 |
| ivar.variants | 1.4.4-bc.1 | sha256:96a28c9ad49bdef41644cdd08deb6162555ec3e986e989124ac0ccc9fb162993 | sha256:535706369be0add1d6ee6ffdd1987ee2e3227eaeae8ccc564f32858708510860 | sha256:46da0c6ff9b3ec30d2e510189feec2455c2bd73e250051bb2081b8ad5cfbc9bf | sha256:fa9bd573337129d76375fd91e9a06cd13379dd1ca025816ad300e453b8cfe925 |
| jq.query | 1.8.2-bc.1 | sha256:997af505aebecd7493e047bffdb07b965de4e6edeb3516896eca7c85c0e7c54c | sha256:beeaa57ec5a74aa47c1848dfb7b0655cf55eed43ee8c033ef2a8394322b0c093 | sha256:c959e882a665d557612d2261d5e5dcd1f51a9fc57e687d11f1bdef3ffd732889 | sha256:6ffdd2b71e09e48dc021629b8c8e7c12f6e826e08158b2bbc7c8c3039da91f78 |
| kalign.align | 3.6.0-bc.1 | sha256:f7bbfdec022d93a6d2d660f8904fa2d74751f76ebd3dbd18f5dbc105ef88b294 | sha256:f4ed159a1db474a9b5f36eeebac209d09ea87341cb612fc7221b1a60386afd63 | sha256:ea070a5dd1170478d1a38e284afbf3511cc49db7f59c146e616b55322edfa8d4 | sha256:6e372994e1c56326beae5500240081c202016295983a1af6f88123052c37ec42 |
| ksw2.align | 0.1-bc.1 | sha256:be40bbf067bc4a3328d122a38d3a965cb1e6f510a737833a1fe3fc175ae7f256 | sha256:82fb545cede161cadb9296e54e3c8d683e86028aa3a9ed8c0cb274ff82ab0937 | sha256:5bbe0763083c76781c9f631e8e6c773be0ee40f2bdb878014a3b3a38022861fc | sha256:ea33f214c73c9f4aaf7ccfb701bfee0440ccce2e5ea75f66e194be83483858f4 |
| lastz.align | 1.4.58-bc.1 | sha256:f2c0ff55af7d5beec17a0027b473b37891f89a7cbf8563390d4fdcdd45c4c4c1 | sha256:afe34e40b0149ca14d728dc5151b4ec68602022ce6ac3ee5562f788eb5c6443e | sha256:affba7abbe5b88c682705c0c38d742d2e973dc9652f0900f6042c12d95afd3f3 | sha256:4996d7d65496e7602e99c1d21e7b32a6330ee4b8c07e223b9c2b20184ffcc3eb |
| minimap2.align | 2.22-bc.1 | sha256:a2760b2468f3fa6b44379adbe88ffb9474adbe11ee127ed94c09c520c5ad9f17 | sha256:201cc550c7dbe6e962babb5bb2ce2c924ebfb77d89d38f7e21590cdb834efeb4 | sha256:06b67aef3efba08574f7c5bb593a806353dc8a3513a41800290e27b1b87e15d0 | sha256:865c9737f4ea1099f2b3f70870ad365274f37edbbb11fce5b0c33160f72bef70 |
| minimap2.index | 2.22-bc.1 | sha256:0e57527bd483079466d0ba88bda8c1e53ef87b8890e535d4dfe716828dc07266 | sha256:201cc550c7dbe6e962babb5bb2ce2c924ebfb77d89d38f7e21590cdb834efeb4 | sha256:06b67aef3efba08574f7c5bb593a806353dc8a3513a41800290e27b1b87e15d0 | sha256:865c9737f4ea1099f2b3f70870ad365274f37edbbb11fce5b0c33160f72bef70 |
| modbam2bed.summarize | 0.9.5-bc.1 | sha256:a42fd5539c0d114889d1e4dff139d0ab3264a3c51fb3cc9139fad8b627dec0d1 | - | sha256:9ddea54ebb9999bffde9c4f928c79c6e1abf0ea0c9946f04b016b69f6ca10acd | sha256:16306736cd4ccd32197d9f759500075869834ded42f3dca48b37af569f165744 |
| mummer4.nucmer | 4.0.1-bc.1 | sha256:36dd09da1ac6d12898f1537294db86837325e099d2b4dc9afe8d689db0b4ddd0 | sha256:e10d0db701f0efd2a3b91e7bb36f047761e5fc1875dee1a47cfb5f224d92caa5 | sha256:d7d61cbabf185114c5ed247eb71e77aa5d62bcd1e70a689edfd054ff8a17e2a1 | sha256:ac4e53654d58543cba12c6fd1a85bd20f429bcc9e577a60c572a8221a7460041 |
| muscle.align | 5.3-bc.1 | sha256:d7e54e9dbfa9a6ae4e78f584d433f5a9d509117bcf276c3bd203ccfe7b65d030 | sha256:6abb67e087b4c2651e1435dc6e7a8809b805ac7728cf5fc4b0106609424e32ad | sha256:c1ebf0f6b219b6f5c57001741eed17ed89ea68c7e7221cd75247a4f72c43d351 | sha256:63c746709fa3f65fac644de0e3c5ace1ce4f3ddd406351c32a9042f14dddc15d |
| muscle.disperse | 5.3-bc.1 | sha256:e567c7bf1d473d171a49865f3a801f6837634f93d80499ad852195b56cd78c09 | sha256:6abb67e087b4c2651e1435dc6e7a8809b805ac7728cf5fc4b0106609424e32ad | sha256:c1ebf0f6b219b6f5c57001741eed17ed89ea68c7e7221cd75247a4f72c43d351 | sha256:63c746709fa3f65fac644de0e3c5ace1ce4f3ddd406351c32a9042f14dddc15d |
| muscle.resample | 5.3-bc.1 | sha256:94fadb28b50024288b61ce02c4212f676787faf542dfa8e5fd0c95fa3ac54658 | sha256:6abb67e087b4c2651e1435dc6e7a8809b805ac7728cf5fc4b0106609424e32ad | sha256:c1ebf0f6b219b6f5c57001741eed17ed89ea68c7e7221cd75247a4f72c43d351 | sha256:63c746709fa3f65fac644de0e3c5ace1ce4f3ddd406351c32a9042f14dddc15d |
| muscle.super5 | 5.3-bc.1 | sha256:393fba4661376e11f802a0bb8be281c76b16da896227d49a7910b3202166dcf7 | sha256:6abb67e087b4c2651e1435dc6e7a8809b805ac7728cf5fc4b0106609424e32ad | sha256:c1ebf0f6b219b6f5c57001741eed17ed89ea68c7e7221cd75247a4f72c43d351 | sha256:63c746709fa3f65fac644de0e3c5ace1ce4f3ddd406351c32a9042f14dddc15d |
| prodigal.predict | 2.6.3-bc.1 | sha256:db7b26b527678acd4803ed8ed68f90bbaa7363911996182b59bb367e304c2fe6 | sha256:cf04dc4ec3879fccc8fdf1ac6e2b45ac9a252baec7b897e0867f0a43cd3557b2 | sha256:0a7e33df237e20237a62deea7c9d5a240716e7faabe0630655d848ca901e8ab1 | sha256:21b8733eb89cf44781d0e1c0c24402f2e2139461e8576736ddde0805374542ae |
| samblaster.markdup | 0.1.26-bc.2 | sha256:935c9ce2694cac31615f43f41852f6f16d30a632efd3d73d874e549ac5bc3de1 | sha256:4ea2cf0796e4004388260a05d6c71810c818f13c50c66f5f1450bf0e29cb9a8f | sha256:df6915308b3088fefa9d6978bf3909ee9cf8948421e85b192679a2f0943a73cb | sha256:2dc472beef293b0461f8e093b1b90d88d3aad952078f081138466a4da4a80810 |
| samtools.collate | 1.21-bc.1 | sha256:cc763a11ff459769e259da4195cfa995f68cc1b177f30ae2969ffa5fd0bf9bee | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.coverage | 1.21-bc.1 | sha256:77d836986b05b1633b66c0bbbbac53920903969baee104364f96701ec692a5ac | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.depth | 1.21-bc.1 | sha256:c5f7f44c7b290404828342c39b8751d41db99c8721cee54a309d63c2392ad405 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.dict | 1.21-bc.1 | sha256:5fe602d40b3f407bef0640250338b974fc5e5fd2f5b4e7b4942bc2ad7f7aae66 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.faidx | 1.21-bc.1 | sha256:b9ae511a48fcfda1be080ddc042bcec1dadee528957cb2d2df3a45bb31f5ba26 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.fasta | 1.21-bc.1 | sha256:f0e4199373bf3edd75d36c020b7b52ccc5601bff477b250aa89940e835b6d559 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.fastq | 1.21-bc.1 | sha256:033c4068c6a0a474e9659da6861910a908682a97d9918aafe70dabcc9d173ac8 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.flagstat | 1.21-bc.1 | sha256:042dd03dfcc51f5a1e2e44841fc50cac554bdec3877d1961c8643110370f7cf9 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.index | 1.21-bc.1 | sha256:0539edeb7d35f2d07c0598cf43c558d34bd6bd0296bc55ea3238fd35db928179 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.markdup | 1.21-bc.1 | sha256:ee7c9d8571bf5208239a9efda14d8e6afe5b2c8d47194c2c73424ad95f545aef | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.merge | 1.21-bc.1 | sha256:fc603df81a68caff5a2993014c7b3615f95ee5aa4c18cca792834a40c48af35e | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.mpileup | 1.21-bc.1 | sha256:b960648e14723a09ae6c11f2460b2dd12e66c56453c2e7130b6e0aad4f9fccac | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.sort | 1.21-bc.1 | sha256:b8baa3d6dc87d1e03f765a4a3c86e5f5b2703eb55b7e94a07954cb671378ffc0 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.stats | 1.21-bc.1 | sha256:0c9cabe5f8e899c1caccc0e59e3fe7d506526483144dbb37d36ff746c8d3fbce | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| samtools.view | 1.21-bc.1 | sha256:003e117ad180f395b4a58073e7aa9a8aab8395471e16f350bb0712722ad82428 | sha256:3d77bee78c3aa1b93bfec85a2a3cf9e0bee67b330223c04b0b1e1ae969c30602 | sha256:89c2678d8ad9c8c1b471ae0fd26fa87d420b367df8a9c186a16ec6b6e959bda9 | sha256:455c14fe851e9a06c327c0d3f8e0b1e172ad9754bf37c835dab87e52a9aa960b |
| sed.script | 4.10-bc.1 | sha256:dcddc96f4955786ef28a18a327983709ad95999c5e7e5acba372300cd6db55fb | sha256:4e517b833d2435146bd330ea2626fb8779cd65e0fe1e0e73418b2d8a0fdec474 | sha256:7076c52fe379cc3bba5b2a443867ba64ae7e00e07c87fb650967f6321fc3eeef | sha256:f3499bc0427ea2f506e8bd236bc58d2e587ead6a9cd327b4ddbaaf76f6893cea |
| seqtk.comp | 1.5-bc.1 | sha256:19e445ecb961c9b7b826bf61143d9557d62f3b5738b03557d897c0fe4f3a113c | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.cutN | 1.5-bc.1 | sha256:df53b67689b4f7d028adc4b45a70c0e3488e8ed19ef652a874714fdf7e878638 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.dropse | 1.5-bc.1 | sha256:d515e227ee6501d3cd015f448be574759a6215a79bc3713d7ed7eb9ffbcff3bc | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.famask | 1.5-bc.1 | sha256:a623cf9eb847434a65d13e2c63a9c41e11702599aaea6cb186c9eff659397938 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.fqchk | 1.5-bc.1 | sha256:b0dda6470a4158b9c064a6c2894385fa3cd7b73c320d8b12c2ee45a1ff6a0a95 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.gap | 1.5-bc.1 | sha256:18710e415173a94ae27660b5b1f9021810eb8f6dad6225d5278ba62db7c8ef44 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.gc | 1.5-bc.1 | sha256:ffa0d3b1ea908bbba67fbc90062f7ef25db031619a032fceb3a2915355557008 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.hety | 1.5-bc.1 | sha256:c1c0d08127a60ff743fd6f77fe519af90852d603b06776c60bc289ee43994b0a | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.hpc | 1.5-bc.1 | sha256:805b0678e06f4366206069c66908b363c2af43972da3987d5ee4fd61ad66f09b | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.hrun | 1.5-bc.1 | sha256:9db36296be6728b8fdecd91141f323f063dbf652ef78d02858c7fbb7442e8726 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.listhet | 1.5-bc.1 | sha256:8b6c093f110f5356d8abd03a10915cce46fb84c4bf397e883344bb66a795d9ec | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.mergefa | 1.5-bc.1 | sha256:73b185ab29913e8e7e1b7798f6ddce9ebc2cc42195e6ac5f29463af85665f4c5 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.mergepe | 1.5-bc.1 | sha256:ba0997d51b3b53635e65fff4a2e05336012559bda25e558b6957a588ea63502a | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.mutfa | 1.5-bc.1 | sha256:06b40fe393bd21c57bc669558d371a29eb0885ab4b84bf0adffdc1cfd9b24dac | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.randbase | 1.5-bc.1 | sha256:fac7e17ba28e983c69beced4ae6e5394b93f72459c74e74259c55f81e2de0776 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.seq | 1.5-bc.1 | sha256:7c03242dc49ceb5e29119ef0869bb9b82b05fb5ed0f47cd91cffda12540171ce | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.size | 1.5-bc.1 | sha256:c6e6d65b5eb5fc1f5f5ca8ecf358ffaf8d0814510367bae87a64b8506644fb9f | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.subseq | 1.5-bc.1 | sha256:a065d373f66bb1051c0b4acfbfd9cd5f9cc91e026c429ee72ab5512b5adb4eea | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.telo | 1.5-bc.1 | sha256:2ba2742e1f5d412a73ecf7792d9688ae32005c9e945ac6a3b8b9c3a66eac6c9f | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| seqtk.trimfq | 1.5-bc.1 | sha256:58106157ea2274849c9bdd64aa6ae457a570bb591ac9435548b51227654f8e38 | sha256:c5afb652e446044a0169241c389405453a4eeb34deb074f3019c13431ed399e4 | sha256:b9bc628ba09d26e2f5958be7b57679126091f1e001f83660e2376249da167f33 | sha256:c2f9ff8a8256189b785c3b4eeddcf177cae0291cdcfe8157b059a9d162da0296 |
| ssw.align | 1.2.5-bc.1 | sha256:ec9abd488a8b5d9e68cbd732878bd3cab4b8e46ec8735ee234fc6a2a5b67bc69 | sha256:c2b7261bc65007e82506ce169c75871dfd78eb812064c3f355475290421ca1ea | sha256:26332184c1a58e5bdb9d5899e1b3125c56a34df817d58390f2a55a9709abe9c4 | sha256:322c81412982ba71768c438d1b820a13eba5983acc7761fd9bc264fc0b77ced1 |
| tn93.distance | 1.0.16-bc.1 | sha256:60e41f4c6b275c9b8a4ceeb6a5c6d8d06af16b7f76ff99d86589d7afc41d0d50 | sha256:f3c00d803cf045fe1b6e07f6603e45b2b102059db1da9bfe32dac8fe6ad9e040 | sha256:56db7bf67f00cd11aaa416cb43816d66c2da00e80f1380b9d33bc4250824c047 | sha256:62aa98724a37857d9bc25ce9d38b6219ee5f1206ec39fd559475a380fbc19284 |
| viralconsensus.consensus | 1.0.4-bc.1 | sha256:b9884c82cee79400ed44a15963ed702b75bf72795bde7987269a83832ee3f9d2 | sha256:de3a5f669a2897867725bd1e5c6863c2f0fa4145795c0920913fa5dde73c1e64 | sha256:501a8064318c810c10ac01746614b302e16ea6e7ae1376784840109a2cb6502b | sha256:4d8b8ca018da7aa59f6c54a004b2981643780e9b7c2551ab3dec3e76a7c49126 |


