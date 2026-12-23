# SpaceBio Satellite

A small command-line program that lets you **lend a little of your computer to SpaceBio**.

It asks the SpaceBio core for a small task ("search *microgravity* in Europe PMC for 2023"), runs that search against the public scientific databases **from your computer**, cleans the papers it finds and sends them back. The core then checks a sample of every batch against the original source before it accepts anything. You earn points and a place in the (opt-in) community ranking.

> **Status: alpha.** The program works with the production site, https://www.spacebio.space. Besides papers it can lend your computer for meaning-search vectors, entities in papers, gene-expression comparisons and the requests of SpaceBio's weekly data collections (see *Install*). It is tested against a faithful stand-in of the SpaceBio core ([`devtools/mock_core.py`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/devtools/mock_core.py)) and against recorded answers of the real databases. The API contract is in [`docs/CONTRACT.md`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/docs/CONTRACT.md).

## What it does, and what it never does

| It does | It never does |
|---|---|
| Fetch papers (title, abstract, authors, journal, year, identifiers) from Europe PMC, PubMed, Crossref and OpenAlex | Delete, merge or edit anything in SpaceBio: it can only **add** records |
| Talk **only** to the hosts the core lists for each task, over https, at a polite pace | Post anything anywhere, or run any other pipeline of SpaceBio |
| Keep your access token in the operating system's keyring | Send your IP, user name, host name, files, other programs or your own API keys to SpaceBio |
| Save every batch locally before sending it, so a crash loses nothing | Run in the background by itself: it works only while you run it |
| Show exactly what would be sent (`--dry-run`) | Follow a redirect to a host the task did not allow |

Run `spacebio-satellite privacy` for the full statement.

## Install

You need Python 3.10 or newer.

```bash
pipx install spacebio-satellite          # recommended: its own isolated environment
# or
pip install spacebio-satellite
```

`pipx upgrade spacebio-satellite` updates it. If you installed it from GitHub before it was on PyPI, switch once with `pipx install --force spacebio-satellite`.

The development version, straight from GitHub:

```bash
pipx install git+https://github.com/jcleydsonsilva/spacebio_satellite
```

From a clone of this repository:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Two commands are installed and are identical: `spacebio-satellite` and the short `sbsat`.

**Optional: meaning-search vectors.** To lend the computer for the papers' vectors too (task `embed/1`), install the `vectors` extra. It adds PyTorch and sentence-transformers (about 2 GB) and needs 2 cores, 3 GB of memory and 3 GB of free disk:

```bash
pipx install "spacebio-satellite[vectors]"
# or, in an environment that already has the program
pip install "spacebio-satellite[vectors]"
```

**Optional: entities in papers.** The `entities` extra (task `ner/1`) adds transformers and PyTorch. The program then reads papers with seven pinned biomedical models to find genes, species, drugs and diseases. It needs 2 cores, 4 GB of memory and 7 GB of free disk (the models are downloaded once).

**Optional: gene expression.** The `expression` extra (task `de/1`) adds pydeseq2 0.4.12. The program then computes DESeq2 comparisons for studies that published only a count table. It needs 2 cores, 4 GB of memory and 2 GB of free disk.

```bash
pipx install "spacebio-satellite[vectors,entities,expression]"
```

Each extra is turned off for one run with `--no-vectors`, `--no-entities` or `--no-expression`.

**Slow requests (no extra needed).** By default the program also accepts `fetch/1`: a few addresses of Launch Library 2, which allows 15 requests an hour for each internet address. It fetches them one every four minutes and uses almost no processor time. It also accepts `fetch/2`: the requests of SpaceBio's weekly collections (NASA OSDR, NCBI GEO, Grants.gov, USAspending, Crossref, DataCite, Wikidata), at most one a second per database. `fetch/3` means that this version also asks the PRIDE Archive and ProteomeXchange at EMBL-EBI (proteomics projects); the tasks are the same. `--no-fetch` turns them all off.

## First steps

```bash
spacebio-satellite privacy            # 1. read what leaves your computer
spacebio-satellite login              # 2. connect this computer (you approve in your browser)
spacebio-satellite run --dry-run      # 3. see what one task would send, sending nothing
spacebio-satellite run --for 30m      # 4. work for half an hour
spacebio-satellite status             # your points, limits and outbox
```

**Login** uses the *device flow*: the terminal shows an address and a short code, you open the address in your browser (where you are already signed in to SpaceBio with Google), check the code, read the consent text and approve. The terminal then receives a token. You never type a password in the terminal.

## Commands

| Command | What it does |
|---|---|
| `login [--label NAME] [--no-browser] [--allow-plaintext-token]` | Connect this computer. `--label` names it in your devices list on the website. |
| `logout [--local-only]` | Revoke this device on the server and delete the local token. |
| `status` | Your account state, tier, points today and left, focus, outbox and local totals, and this machine: its budget and which kinds of work it can run. |
| `run [options]` | Work. See below. |
| `focus [WORDS...] [--clear]` | Show or set the topics you prefer (kept on your account). |
| `outbox [--flush] [--clear [--yes]]` | List, send or discard batches saved locally and not yet confirmed. |
| `history [-n N]` | What the core decided about your recent batches. |
| `contributions [--new\|--completed] [--limit N] [--page N]` | The papers you added to SpaceBio, with title, link and points (the same list as the website's "What you added" page). |
| `privacy` | What leaves your computer. |
| `doctor` | Check Python, keyring, folders, server, version, clock, login and outbox. |
| `version` | Print the version. |

Options valid for every command, before or after it: `--server URL`, `--json`, `-q/--quiet`, `-v/--verbose`.

### `run`

```bash
spacebio-satellite run --for 1h30m                       # stop starting tasks after 90 minutes
spacebio-satellite run --max-tasks 5                      # five tasks, then stop
spacebio-satellite run --once                             # ask once; stop even if there is nothing to do
spacebio-satellite run --focus radiation,plants --focus-only
spacebio-satellite run --skip-source openalex
spacebio-satellite run --dry-run --show-payload           # fetch one task, print the exact batch, send nothing
spacebio-satellite run --max-cpu 75% --max-ram 12G        # lend more of a big computer
```

| Option | Meaning |
|---|---|
| `--for TIME` | Work this long (`30m`, `2h`, `1h30m`, `90s`; a unit is always required). No new task starts after it; the one in hand finishes. |
| `--max-tasks N` | Stop after N tasks. |
| `--once` | One claim, then stop. |
| `--dry-run` | Fetch and clean one task but **send nothing and lease nothing**. Pending batches of earlier runs are left alone. |
| `--show-payload` | With `--dry-run`, print the batch as it would be sent. |
| `--focus WORDS` | Prefer tasks about these keywords (comma separated, repeatable). `--focus-only` accepts nothing else. |
| `--skip-source NAME` | Never take tasks for this database (`europepmc`, `pubmed`, `crossref`, `openalex`). |
| `--no-wait` | Do not wait for the verdict after sending; it is collected on the next run. |
| `--max-batch-records N` | Send at most N records per batch (the server's limit still applies). |
| `--max-cpu N\|P%` | Cores the work may use: a number (`4`) or a share (`75%`). Default: half. Also `SPACEBIO_SATELLITE_MAX_CPU`. |
| `--max-ram GB\|P%` | Memory the work may use: gigabytes (`8`, `8G`) or a share (`50%`). Default: half. Also `SPACEBIO_SATELLITE_MAX_RAM`. |
| `--allow-battery` | Keep working on battery. By default a laptop waits until it is plugged in. Also `SPACEBIO_SATELLITE_ALLOW_BATTERY=1`. |
| `--no-nice` | Do not lower the program's priority. By default your own programs come first. |
| `--raw-reads` | Also quantify raw sequencing reads with fastp and Salmon (`quant/2`, see below). Off by default: each run is a large download. |
| `--raw-reads-max-gb GB` | The largest run to take (default 5). |
| `--amplicon` | Also make 16S/ITS microbiome tables with DADA2 and IDTAXA (`amplicon/1`, see below). Off by default: each study is a large download. |
| `--amplicon-max-gb GB` | The largest study to take (default 5). |
| `--metagenome` | Also profile shotgun metagenomics samples with MetaPhlAn 4 (`metagenome/1`, see below). Needs about 24 GB of memory and 40 GB of disk; off by default. |
| `--kraken` | Also profile shotgun metagenomics samples with Kraken2 (`kraken/1`, see below), GeneLab's lighter method. Needs about 12 GB of memory and 20 GB of disk; off by default. |
| `--assemble` | Also assemble microbial isolates from their raw reads with fastp and SPAdes (`assemble/1`, see below). About 12 GB of memory, 25 GB of free disk, half an hour to two hours per task. |
| `--chipseq` | Also align ChIP-seq, CUT&RUN and CUT&Tag reads with fastp and bowtie2 (`chipseq/1`, see below). About 8 GB of memory and 15 GB of free disk; the genome's index (0.2 to 4 GB) is kept. |
| `--proteomics` | Also find and measure the proteins of mass spectrometry studies from their raw files with Sage and MS2Rescore (`proteome/1`, see below). About 16 GB of memory, 4 GB of disk for the programs (kept), and a little more free disk than the size of the study while it works. |
| `--proteomics-max-gb GB` | The largest study to download for `--proteomics` (default 20 GB). |
| `--metabolomics` | Also find and measure the metabolites of LC-MS studies from their files with OpenMS and MassBank (`metabolome/1`, see below). About 8 GB of memory, 2 GB of disk for the programs (kept), and one and a half times the size of the study in free disk while it works. |
| `--metabolomics-max-gb GB` | The largest study to download for `--metabolomics` (default 20 GB). |
| `--single-cell` | Also group the cells of single-cell studies and name their types from published count matrices with scanpy (`singlecell/1`, see below). About 12 GB of memory, 8 GB of disk, some minutes a task. Off unless you ask. |
| `--single-cell-max-gb N` | The largest study to download for `--single-cell` (default 5 GB; deleted after each task). |
| `--methylation` | Also count the DNA methylation of bisulfite sequencing runs with Trim Galore and Bismark (`methyl/1`, see below). About 16 GB of memory and 60 GB of free disk; the genome's indexes (0.6 to 12 GB) are kept. |
| `--mirna` | Also count the microRNAs of small RNA-seq samples (`mirna/1`, see below). About 4 GB of memory and 5 GB of free disk; the reads of a sample (about 0.25 GB) are deleted after each task. |
| `--isolates` | Also annotate assembled isolate genomes (microbes from the ISS and spacecraft clean rooms) with Bakta and AMRFinderPlus (`isolate/1`, see below). About 4 GB of memory and a 1.5 GB database kept on disk; macOS and Linux on x86. |
| `--metagenome-max-gb GB` | The largest sample to take with `--metagenome` or `--kraken` (default 5). |

### Fitting the work to your computer

The program reads the cores, the memory, the free disk space, the graphics acceleration (Apple `mps`, NVIDIA `cuda`) and the power supply, using the standard library only. With each request for work it sends the **budget you allow**, in whole numbers (cores, gigabytes of memory, free gigabytes, kind of acceleration) and nothing that identifies the machine; SpaceBio then offers only the kinds of work that fit. `status` shows the budget and which kinds this computer can run; when nothing fits, `run` says what is missing (for example `chat/1: needs 12 GB of memory`).

It also sends the computer's own cores and memory (whole numbers), and with each batch the processor time the program used for it (with `--chat`, the tokens the model read and wrote), so SpaceBio can count the processing each person lends; `status` shows the total of all your computers.

The threads of the numeric libraries (OpenMP, BLAS, Accelerate, MKL, PyTorch) are capped to the cores you allow, and with `--chat` Ollama is told the same (`num_thread`), so the program never takes more of the processor than you gave it.

With no limit given, `run` works until you press **Ctrl-C**. The first Ctrl-C finishes cleanly (the task in hand is given back and nothing is lost); a second one stops at once.

### Meaning-search vectors

With the `vectors` extra installed, `run` also offers `embed/1` (turn it off with `--no-vectors`): SpaceBio lends a handful of papers that have no vector yet, the program reads their public abstracts with the S-BioBert model and sends back the vectors (768 numbers per paper). This work comes before new paper searches. The program runs **only** the model and revision written into it and refuses a task that names any other, so SpaceBio can never make it download something else; the model (about 420 MB) is downloaded from Hugging Face the first time. SpaceBio re-computes a sample of every lease before saving anything, and one vector that does not agree counts a strike. It uses the cores you allow and the graphics acceleration it found (`mps`, `cuda`).

### Raw reads

Many studies of NASA OSDR and NCBI GEO published only their FASTQ files. With `run --raw-reads` the program also offers `quant/1`: SpaceBio lends **one sequencing run**, and the program

1. installs the toolbox the task names once: micromamba (official build, SHA-256 checked) and then fastp 1.4, Salmon 2.13, sra-tools and Snakemake as conda packages from conda-forge and bioconda, each checked by SHA-256 against SpaceBio's pinned list and installed offline (about 80 to 150 MB; no admin rights, no conda needed);
2. downloads the organism's reference once, from Ensembl files whose SHA-256 is checked; its own Snakemake workflow builds the index from them (about 1 GB on disk and 4 GB of memory for a minute for human; kept for the next runs);
3. **streams the reads from ENA or OSDR into fastp: the downloaded reads are never written to your disk**, and their md5 is computed on the way. fastp trims adapters and low-quality bases and drops reads that become too short; what it keeps is written compressed in a temporary folder, read by Salmon and deleted (so a run needs about as much free disk as its download while it runs); its HTML quality report stays on your computer (`quant/reports/<run>.fastp.html`) (a run found only in the NCBI SRA is a `.sra` file: written to a temporary folder, checked, turned into FASTQ with `fasterq-dump` and deleted);
4. sends nothing if an md5 or a size differs from the archive's; otherwise sends the gene counts, Salmon's summary and fastp's summary (reads in and kept, quality, adapters).

The workflow (`workflows/quant.smk`) is part of this program: SpaceBio names it and can never send code to run. Salmon 2 gives byte-identical results on every computer, so SpaceBio checks a run by lending it to someone else and comparing. When every run of a study is done, SpaceBio adds them up into a counts table that `de/1` then compares. macOS and Linux only (on Windows, use WSL). `--raw-reads-max-gb` sets the largest run you accept (runs go from under 0.1 GB to 20 GB).

### Microbiome tables (16S and ITS)

Some amplicon studies of NASA OSDR published only their raw reads. With `run --amplicon` the program also offers `amplicon/1`: SpaceBio lends **one target of one study** (16S or ITS, all its samples, since DADA2 learns its error model from the whole run), and the program

1. installs the `amplicon-1` toolbox once (R 4.5, dada2 1.38, DECIPHER 3.6 and cutadapt 5.2 as conda packages, each checked by SHA-256; about 400 MB);
2. downloads DECIPHER's training set once (SILVA r138.2 for 16S, 300 MB; UNITE 2025 for ITS, 120 MB), checked by SHA-256 and kept;
3. downloads the reads into a temporary folder, checking each file's size, md5 and read count against the archive;
4. cuts the primers when the reads still have them, chooses the truncation from the read quality, and runs DADA2 and IDTAXA with the settings NASA GeneLab uses (`workflows/amplicon.R`, part of this program);
5. sends the three tables (taxonomy and counts, ASV sequences, reads kept at each step) and deletes the reads.

DADA2 gives the same tables on every computer, so SpaceBio checks a study by lending it to someone else. A study needs free disk for its reads while it runs (`--amplicon-max-gb`, default 5 GB). macOS and Linux only (on Windows, use WSL).

### Shotgun metagenomes

Some shotgun metagenomics studies of NASA OSDR published only their reads. With `run --metagenome` the program also offers `metagenome/1`: SpaceBio lends **one sample**, and the program

1. installs the `metagenome-1` toolbox once (MetaPhlAn 4.1, bowtie2 and fastp as conda packages, each checked by SHA-256; about 850 MB);
2. downloads MetaPhlAn's database and its prebuilt bowtie2 index once (3.3 GB and 23 GB, as `metaphlan --install` does, each checked against SpaceBio's pin; nothing is built here);
3. downloads the sample's reads into a temporary folder, checking each file's size, md5 and read count against the archive;
4. runs fastp and MetaPhlAn with the settings of NASA GeneLab's pipeline (GL-DPPD-7107-B);
5. sends MetaPhlAn's profile (the share of each species) and fastp's summary, and deletes the reads.

MetaPhlAn keeps its index in memory: SpaceBio lends these samples only to a computer that allows about 24 GB of memory and 40 GB of free disk. MetaPhlAn gives the same profile on every computer, so SpaceBio checks a sample by lending it to someone else. macOS and Linux only (on Windows, use WSL).

**Less memory?** With `run --kraken` the program offers `kraken/1` instead (or as well): the same samples, profiled with Kraken2 2.1.6 as step 19 of GeneLab's pipeline, with Kraken2's PlusPFP database capped at 8 GB (5.5 GB download, checked against the publisher's md5; 8.6 GB kept). It needs about 12 GB of memory and 20 GB of free disk. Only Kraken2's report (how many reads went to each taxon) and fastp's summary are sent. Kraken2 classifies fewer reads than with GeneLab's full 167 GB database, so its tables are kept apart from MetaPhlAn's. Some samples are metatranscriptomes (RNA reads, which show the active organisms): they are processed the same way, and the server keeps their tables apart.

**Microbial genomes?** With `run --isolates` the program offers `isolate/1`: SpaceBio lends one assembled genome of a microbe isolated on the ISS or in a spacecraft clean room. The program measures it (contigs, N50, GC) and, for a bacterium, annotates it with Bakta 1.12.2 and screens it with AMRFinderPlus 4.2.22 for resistance, stress and virulence genes (fungi get the statistics only). Tasks last a few minutes and need about 4 GB of memory; the first one downloads the toolbox (350 MB) and the databases (1.5 GB), kept for the next. Only numbers and gene names leave your computer; the genome is deleted.

**Only reads?** With `run --assemble` the program offers `assemble/1`: one isolate whose study published only reads. The program downloads a pair of FASTQ files (about 2 GB), trims them with fastp, assembles them with SPAdes 4.3.0 in `--isolate` mode and sends the assembly's statistics and a checksum of its contigs; the reads and the contigs are deleted.

**Where proteins sit on the genome?** With `run --chipseq` the program offers `chipseq/1`: one sequencing run of a ChIP-seq, CUT&RUN or CUT&Tag study that published only its reads. The program downloads the organism's genome from Ensembl once (checked by SHA-256) and builds bowtie2's index of it (two minutes for Arabidopsis, about half an hour for human or mouse; kept), downloads the reads, trims them with fastp 1.4.0, aligns them with bowtie2 2.5.5 and sends the positions of the fragments that map once (a few MB to some tens of MB) with the counts of every step. No sequence leaves your computer; the reads and the alignments are deleted. SpaceBio finds the peaks, because that needs every sample of the study and its controls.

**Proteomics?** With `run --proteomics` the program offers `proteome/1`: a whole mass spectrometry study of the PRIDE Archive. The program downloads its Thermo raw files, turns them into an open format (mzML), looks for the peptides with Sage 0.14.7, scores the matches again with MS2Rescore 4.0.2 (which predicts each peptide's spectrum and retention time) and sends one table: the proteins found at 1% false discoveries and their quantity in each sample, label-free (MaxLFQ) or TMT. No spectrum leaves your computer, and the files are deleted. A study of six runs (5.4 GB) took about half an hour of work on a 10-core Mac, without the download, and 4 GB of memory; by that measure the larger studies, of 27 to 62 GB, take three to six hours; they need `--proteomics-max-gb`. It works on Linux (x86) and on Macs with an Apple chip, which need Rosetta (`softwareupdate --install-rosetta`). Raw files are read with Thermo Fisher's RawFileReader library, which comes inside the ThermoRawFileParser package under Thermo's own licence; the other programs are free software. Data-independent (DIA) runs, SILAC and the files of other makers' instruments are not covered.

**Metabolomics?** With `run --metabolomics` the program offers `metabolome/1`: a whole study of MetaboLights made by liquid chromatography and high-resolution mass spectrometry. The program downloads its files (mzML, or Thermo raw files, which it turns into mzML), finds the features of every run with OpenMS 3.6.0 (a feature is one ion at one retention time), aligns the retention times, measures every feature in every run, joins the ions of one compound and compares the fragment spectra with MassBank's. It sends one table: mass, time and area of each feature in each sample, and the MassBank record its spectrum agrees with, when one does. No spectrum leaves your computer, and the files are deleted. A study of 42 files (1.4 GB) took two minutes on a 10-core Mac, without the download. It works on Linux (x86) and on macOS 14 or later; Thermo raw files on a Mac with an Apple chip also need Rosetta, and are read with Thermo Fisher's RawFileReader under Thermo's own licence. Gas chromatography, triple quadrupoles and the files of other makers' instruments are not covered.

**Single cell?** With `run --single-cell` the program offers `singlecell/1`: one single-cell RNA-seq study, or one tissue of it, whose authors published how many molecules of each gene each cell had, but not which cell is what. The program downloads those matrices (usually 10 to 400 MB, up to 4 GB; no sequencing reads), leaves out empty droplets, damaged cells and doublets, groups the cells with scanpy 1.10.4 and names each group from its marker genes. It sends the groups, their types, the points of the maps and the counts added up per cell type and sample; the matrices are deleted. The bone marrow of seven mice (153 MB, 21,551 cells) took three minutes and 5.3 GB of memory on a 10-core Mac, without the download. It asks for 12 GB of memory, because some tissues have more cells.

**DNA methylation?** With `run --methylation` the program offers `methyl/1`: one sequencing run of a bisulfite sequencing study that published only its reads. The program prepares the organism's genome for Bismark once (an hour or two for a mouse; kept), downloads the reads, trims them with Trim Galore 0.6.11, aligns them with Bismark 0.25.1 and sends how many reads say that each CpG is methylated and how many that it is not. No sequence leaves your computer; the reads and the alignments are deleted. A task takes hours, so this is for computers that stay on.

**MicroRNAs?** With `run --mirna` the program offers `mirna/1`: one sample of a small RNA-seq study that published only its reads. The program downloads the reads (about 0.25 GB), cuts the adapter with fastp 1.4.0, matches them to the hairpins of miRBase, which come with the task, and sends how many reads each microRNA has. No sequence leaves your computer; the reads are deleted.

### Scripts

`--json` prints one JSON object per line on stdout: events (`login_code`, `batch`, `dry_run`) and a final result. Messages for humans go to stderr as usual. Combine with the exit codes below.

## Writing scripts for SpaceBio (administrators only)

SpaceBio's server has no language model. An administrator's computer with [Ollama](https://ollama.com) can write the scripts of its videos and posts:

```bash
ollama pull gemma3:12b
spacebio-satellite run --chat-only            # keep it running; SpaceBio's jobs send work when they need a script
spacebio-satellite run --chat --for 2h        # scripts and paper searches
```

| Option | Meaning |
|---|---|
| `--chat` | Also take language-model work (`chat/1`). The server gives it only to administrators' computers. |
| `--chat-only` | Only that: no paper searches. |
| `--ollama URL` | Your Ollama, which must be on this computer (default `http://127.0.0.1:11434`). |
| `--model NAME` | Models SpaceBio may ask for (default `gemma3:12b`; repeatable). Any other model is refused. |

The program runs the exact request SpaceBio sends on your local Ollama and sends back only the model's text; SpaceBio checks every script before it is used.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Other failure (also: `doctor` found a failed check) |
| 2 | Wrong usage (bad option, bad duration) |
| 3 | You need to log in (no token, or it expired or was revoked) |
| 4 | Not allowed: account suspended, consent missing or outdated, login refused |
| 5 | This program is too old for the server: update it |
| 6 | Network problem or the server is unavailable |
| 130 | You stopped it with Ctrl-C |

## Where things are stored

| What | Where |
|---|---|
| Access token | Your OS keyring (macOS Keychain, Windows Credential Locker, Secret Service/KWallet on Linux). Never in the settings file. |
| Settings (server, device label, token expiry; **no secrets**) | `config.json` in the platform config folder (`~/Library/Application Support/spacebio-satellite`, `~/.config/spacebio-satellite`, `%APPDATA%\spacebio-satellite`...) |
| Outbox and history | `outbox.sqlite3` in the platform data folder |
| Toolbox (micromamba, fastp, Salmon, sra-tools, Snakemake), reference indexes and fastp reports (`--raw-reads` only) | `quant/` in the platform data folder; delete it to free the space (it is made again when needed); the toolbox environment itself goes to `~/Library/Caches/spacebio-satellite/` (`~/.cache/spacebio-satellite/` on Linux) when the data folder's path has a space, as on macOS |
| Toolbox (R, dada2, DECIPHER, cutadapt) and IDTAXA training sets (`--amplicon` only) | `amplicon/` in the platform data folder; delete it to free the space (it is made again when needed); the toolbox environment itself goes to `~/Library/Caches/spacebio-satellite/` (`~/.cache/spacebio-satellite/` on Linux) when the data folder's path has a space, as on macOS |
| Toolbox (MetaPhlAn, bowtie2, fastp) and MetaPhlAn's database and index, about 22 GB (`--metagenome` only) | `metagenome/` in the platform data folder, or `~/Library/Caches/spacebio-satellite/` (`~/.cache/spacebio-satellite/` on Linux) when that folder's path has a space; delete it to free the space |

If your machine has no usable keyring (a headless server, a container) `login` refuses to store the token unless you choose: set the `SPACEBIO_SATELLITE_TOKEN` environment variable, or pass `--allow-plaintext-token` to keep it in a file only you can read (mode 0600). `doctor` tells you which situation you are in.

### Environment variables

| Variable | Use |
|---|---|
| `SPACEBIO_SATELLITE_URL` | The server (default `https://www.spacebio.space`; `spacebio.space` means the same). Plain `http://` is accepted only for `localhost`. |
| `SPACEBIO_SATELLITE_TOKEN` | A token to use instead of the keyring (headless machines). |
| `SPACEBIO_SATELLITE_HOME` | Keep config and data in one folder (portable use, tests, demos). |
| `OPENALEX_API_KEY` | Your own free OpenAlex key. **OpenAlex now needs one to read more than the first page of a search.** Without it the program still contributes the first page and tells you so. Get one at <https://openalex.org/settings/api>. |
| `NCBI_API_KEY` | Your own NCBI key (optional; raises PubMed's rate limit). |

Your API keys are added **only** to requests that go straight to their own database. They are never sent to SpaceBio and never appear in any output.

Behind a proxy? The standard `HTTPS_PROXY` / `HTTP_PROXY` variables are honoured.

## Troubleshooting

Start with `spacebio-satellite doctor`.

* **"No secure credential manager is available"**: see *Where things are stored* above.
* **"clock … apart from the server"**: leases depend on time; fix your system clock.
* **Exit 5 / "update"**: `pipx upgrade spacebio-satellite` (or `pip install -U spacebio-satellite`).
* **OpenAlex warnings about a key**: set `OPENALEX_API_KEY`, or ignore them (the first page is still contributed) or add `--skip-source openalex`.
* **A batch stays in the outbox**: the network or server was unavailable. `spacebio-satellite outbox --flush` sends it; resending is always safe.
* **"rejected … verification_failed"**: a record did not match its source. This counts as a strike (three suspend the account). Please open an issue if you did not modify the program.

## Try it without the real server

A stand-in core and stand-in databases (serving real recorded answers) ship with the repository:

```bash
python devtools/mock_core.py --port 8765 --tasks 6        # terminal 1

export SPACEBIO_SATELLITE_URL=http://127.0.0.1:8765         # terminal 2
export SPACEBIO_SATELLITE_HOME=/tmp/satellite-demo          # keeps the demo apart from your real settings
spacebio-satellite login --no-browser --allow-plaintext-token
spacebio-satellite run --max-tasks 4
spacebio-satellite history
```

## Development

```bash
pip install -e ".[dev]"
pytest                       # no network, never touches your real keyring
```

* `src/spacebio_satellite/`: `cli` (commands), `api` (the contract's endpoints), `auth` (device flow), `runner` (the work loop), `sources/` (one reader per database), `fetcher` (the only code that talks to the databases), `cleaning` (`paper/1` rules), `outbox` (SQLite), `credentials`, `config`, `output`, `privacy`, `errors`.
* [`docs/ARCHITECTURE.md`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/docs/ARCHITECTURE.md): how the pieces fit, and how to add a database or a task kind.
* [`docs/CONTRACT.md`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/docs/CONTRACT.md): the API contract with the SpaceBio core (a mirror; the core owns it).
* `tests/fixtures/`: real answers recorded from the four databases. The readers are tested against them, not against invented data.

See [CONTRIBUTING.md](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/CONTRIBUTING.md) and [SECURITY.md](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/SECURITY.md).

## Roadmap (not implemented)

The contract reserves `complete/1` (fill in missing abstracts or identifiers) and `mirror/1` (shards of the research-data mirrors). This version runs `harvest/1`, `fetch/1`, `fetch/2`, `fetch/3`, `embed/1` (with the `vectors` extra), `ner/1` (`entities`), `de/1` (`expression`) and, on administrators' computers, `chat/1`, and gives back any other kind it is handed.

## License

MIT (see [LICENSE](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/LICENSE)).
