# Changelog

## Unreleased

Contract v1, additive kind `chipseq/1`.

* **ChIP-seq, CUT&RUN and CUT&Tag.** A few space-biology studies asked where a protein or a histone mark sits on the genome and published only their reads. With `run --chipseq` the program offers `chipseq/1`: SpaceBio lends one sequencing run, the program installs the `chipseq-1` toolbox once (bowtie2 2.5.5, fastp 1.4.0, numpy; about 50 to 110 MB), builds the index of the Ensembl genome the task names once, trims and aligns the reads and sends where the fragments that map once lie, one per position, with the counts of every step. No sequence is sent, and the reads and alignments are deleted. The result does not depend on the number of cores, so SpaceBio checks it with a second computer.

## 0.6.0 (2026-12-20)

Contract v1, additive kinds `quant/1`, `amplicon/1`, `metagenome/1`, `kraken/1`, `isolate/1` and `assemble/1`.

* **Raw reads.** Many studies of NASA OSDR and NCBI GEO published only their FASTQ files. With `run --raw-reads` the program also offers `quant/1`: SpaceBio lends one sequencing run and the program quantifies it with Salmon 2.13 through its own Snakemake workflow. **The reads from ENA or OSDR are never written to your disk**: they stream straight into Salmon and their md5 is computed on the way; nothing is sent if it differs from the archive's. A run found only in the NCBI SRA is downloaded to a temporary folder, checked, turned into FASTQ with `fasterq-dump` and deleted. Only the gene counts and Salmon's summary are sent. Salmon gives the same numbers on every computer, so SpaceBio checks a run by lending it to someone else. Off by default because a run is a large download; `--raw-reads-max-gb` sets the largest run you take (default 5 GB). macOS and Linux (on Windows, use WSL).
* **Toolboxes.** The analysis programs (Salmon, sra-tools, Snakemake) come as a toolbox: conda packages from conda-forge and bioconda, pinned by SpaceBio per platform with the SHA-256 of every package. The program installs micromamba (one file, checksum checked, no admin rights, no conda needed), downloads every package itself, checks each one and makes the environment offline, once (about 80 to 150 MB, kept in `toolbox/` in the program's data folder). The workflows are files inside this program: SpaceBio names one, it can never send code to run.
* **Trimming and a reads QC report.** SpaceBio now lends runs with the `quant/2` workflow: fastp 1.4.0 first trims adapters and low-quality bases and drops reads that become too short, then Salmon quantifies what fastp kept. The downloaded reads still pass through named pipes; what fastp keeps is written compressed in the run's temporary folder and deleted once Salmon has read it, so a run needs about as much free disk as its download while it runs. fastp's HTML report of each run stays on your computer (`quant/reports/<run>.fastp.html` in the program's data folder); only its summary (reads in and kept, quality, adapters, duplication) is sent. The toolbox becomes `rnaseq-2` (the same programs plus fastp, installed once). `quant/1` tasks still work.
* **Microbiome tables.** Some 16S and ITS studies of NASA OSDR published only their raw reads. With `run --amplicon` the program also offers `amplicon/1`: SpaceBio lends one target of one study (all its samples), and the program installs the `amplicon-1` toolbox once (R 4.5, dada2 1.38, DECIPHER 3.6, cutadapt 5.2; about 400 MB), downloads DECIPHER's training set once (SILVA for 16S, UNITE for ITS; checked by SHA-256 and kept), downloads the reads to a temporary folder checking each file's size, md5 and read count, cuts the primers when the reads still have them, and runs DADA2 and IDTAXA with the settings NASA GeneLab uses (its own R script, `workflows/amplicon.R`). Only the three tables (taxonomy and counts, ASV sequences, reads kept at each step) and what was chosen (primers, truncation) are sent; the reads are deleted when the task ends. DADA2 gives the same tables on every computer, so SpaceBio checks a study by lending it to someone else. Off by default; `--amplicon-max-gb` sets the largest study you take (default 5 GB). macOS and Linux.
* **Shotgun metagenomes.** Some shotgun metagenomics studies of NASA OSDR published only their reads. With `run --metagenome` the program also offers `metagenome/1`: SpaceBio lends one sample, and the program installs the `metagenome-1` toolbox once (MetaPhlAn 4.1.0, bowtie2 2.5.5, fastp 1.4.0; about 850 MB), downloads MetaPhlAn's database and its prebuilt bowtie2 index once (3.3 GB and 23 GB, as `metaphlan --install` does, each checked; nothing is built here), downloads the sample's reads checking each file, and runs fastp and MetaPhlAn with the settings of NASA GeneLab's pipeline (GL-DPPD-7107-B). Only MetaPhlAn's profile (the share of each species) and fastp's summary are sent; the reads are deleted. Needs about 24 GB of memory and 40 GB of free disk: SpaceBio lends these samples only to computers that allow that much. Off by default; `--metagenome-max-gb` sets the largest sample you take (default 5 GB). macOS and Linux.
* **Metatranscriptomes.** The RNA reads of microbial communities on OSDR (four studies, about 2 TB) come as ordinary `kraken/1` tasks: nothing changes for the program, and the server keeps their tables apart from the DNA tables.
* **Shotgun metagenomes with less memory.** With `run --kraken` the program offers `kraken/1`: the same samples, profiled with Kraken2 2.1.6 (GeneLab's GL-DPPD-7107-B, step 19) and Kraken2's PlusPFP database capped at 8 GB (5.5 GB download, the tar and its three files checked by md5; 8.6 GB kept). The `kraken-1` toolbox (Kraken2 and fastp, about 250 MB) is installed once. Only Kraken2's report and fastp's summary are sent. Needs about 12 GB of memory and 20 GB of free disk. Off by default; `--metagenome-max-gb` also sets the largest sample here.
* **Isolate genomes.** Microbes from the International Space Station and spacecraft clean rooms: NASA OSDR published their assembled genomes but nothing about what is in them. With `run --isolates` the program offers `isolate/1`: SpaceBio lends one assembly (a few MB), the program measures it (contigs, N50, GC) and, for a bacterium, annotates it with Bakta 1.12.2 and screens it for resistance, stress and virulence genes with AMRFinderPlus 4.2.22; fungi get the statistics only. Needs about 4 GB of memory and, once, a 1.3 GB database; macOS and Linux on x86 only.
* **Assemblies from reads.** A few isolate studies published only their reads. With `run --assemble` the program offers `assemble/1`: SpaceBio lends one sample (a pair of FASTQ files, about 2 GB), the program trims it with fastp and assembles it with SPAdes 4.3.0 `--isolate`, and sends the assembly's statistics and the SHA-256 of the contigs (which are deleted). Needs about 12 GB of memory and 25 GB of disk; half an hour to two hours of work.
* **Toolboxes on macOS.** A conda environment cannot live in a folder whose path has a space (its scripts start with `#!<path>/bin/python`), and the macOS data folder is in "Application Support": the environments now go to `~/Library/Caches/spacebio-satellite/` there (packages already downloaded are reused). Before, `--raw-reads` and `--amplicon` could not install their toolbox on macOS.
* **Second sources.** A file of a run may have a mirror (NASA OSDR's copy of an ENA file, same md5): the program uses it when the first source fails before sending anything.

## 0.5.1 (2026-12-16)

Contract v1, additive kind `fetch/2`.

* **On PyPI.** The first version published on PyPI: `pipx install spacebio-satellite` (with extras, `pipx install "spacebio-satellite[vectors]"`). If you installed it from GitHub, switch once with `pipx install --force spacebio-satellite`.
* **SpaceBio's weekly collections.** Once a week SpaceBio reads public research databases: NASA OSDR, NCBI GEO, Grants.gov, USAspending, Crossref and DataCite, Wikidata. The program now offers `fetch/2` with `fetch/1`: SpaceBio lends up to 30 of those requests, written in full, and the program makes them from your address and sends the answers back as they came. It only asks the databases written into it, at most once a second per database, follows redirects only inside them, and never sends anything of yours (SpaceBio leaves its own keys and e-mail out of the requests it lends). SpaceBio asks a sample again before using them. `--no-fetch` turns both off.
* The vectors of datasets, GEO series, companies and funding calls now come to the `embed/1` part too, after the papers. Nothing to change: they arrive as pieces of text, like papers.

## 0.5.0 (2026-12-15)

Contract v1, additive kinds `embed/1`, `ner/1`, `de/1` and `fetch/1`.

* **Slow requests for SpaceBio.** Some public sources limit each internet address: Launch Library 2 answers 15 requests an hour, so SpaceBio links the flights of only five astronauts a day. The program now offers `fetch/1` by default: SpaceBio lends a few addresses it wrote, the program fetches them from your address, one every four minutes (never more than one a minute), and sends the answers as they came. It only contacts the hosts written into it (`ll.thespacedevs.com`), honours the source's `Retry-After` and uses almost no processor time. SpaceBio fetches one again before using them. `--no-fetch` turns it off.

* **Entities of papers.** With the optional extra installed (`pip install "spacebio-satellite[entities]"`, PyTorch and transformers), the program also offers `ner/1`: SpaceBio lends a handful of papers waiting in its entity queue and the program reads their public titles and abstracts with seven biomedical models (PubMedBERT "BENT" and BioBERT) to find the genes, species, drugs and diseases written in them. SpaceBio reads a sample again before saving anything, then confirms every name with NCBI itself. The models (about 3 to 6 GB) are downloaded from Hugging Face the first time. `--no-entities` turns it off; without the extra nothing changes.
* **Only the pinned models.** The program runs exactly the seven models at the revisions written into it, and refuses a task that names any other, so the server can never make your computer download something else.

* **Gene expression comparisons.** With the optional extra installed (`pip install "spacebio-satellite[expression]"`, pydeseq2 0.4.12 and its scientific libraries), the program also offers `de/1`: SpaceBio lends one study that published only its raw read counts (NASA OSDR or NCBI GEO) and the comparisons to make (for example spaceflight vs ground control). The program downloads the public counts table from the allowed hosts only, checks its SHA-256, runs DESeq2 on every comparison and sends the results. SpaceBio re-computes a sample of the comparisons before loading them. The table is deleted when the task ends. `--no-expression` turns it off; without the extra nothing changes.
* **Only the pinned engine.** A study must be computed with pydeseq2 0.4.12, the version the server uses to check it; a task that names another engine or version is refused.

* **Meaning-search vectors.** With the optional extra installed (`pip install "spacebio-satellite[vectors]"`, PyTorch and sentence-transformers, about 2 GB), the program also offers `embed/1`: SpaceBio lends a handful of papers that have no vector yet, the program turns their public abstracts into vectors with the S-BioBert model and sends them back. SpaceBio re-computes a sample before saving them. These come before new paper searches. `--no-vectors` turns it off; without the extra nothing changes.
* **Only the pinned model.** The program runs exactly one model at one revision, written into the program, and refuses a task that names any other, so the server can never make your computer download something else. The model (about 420 MB) is downloaded from Hugging Face the first time.
* It uses the cores you allow (`--max-cpu`) and the graphics acceleration it found (`mps`, `cuda`), falling back to the processor if that fails.
* Paper searches now reach back to **1950**: the server shares the historical collection with the satellites, oldest years first. Nothing to change on your side.
* `status` says whether the vectors, entities and expression parts are installed; `privacy` lists what they send.
* `status` shows small totals in minutes and seconds ("13 s of processor time"), not "0 h".
* A Keychain entry for the same server left by another copy of the program (macOS error -25244) is replaced instead of stopping the login; if the Keychain still refuses, the message says which entry to delete.
* **`login` describes the computer.** With the login request it sends the same rounded description as a request for work (cores, memory, the default budget, free disk, acceleration) and the kinds of work it can run. The approval page shows them, and SpaceBio stores them with the new device and its name.

## 0.4.0 (2026-12-15)

Contract v1, additive: `machine` in the claim, `cpu_seconds` in a batch, `tokens` in a model answer.

* **The work fits the computer.** The program reads the cores, the memory, the free disk space, the graphics acceleration (Apple `mps`, NVIDIA `cuda`) and the power supply, with the standard library only. By default it lets SpaceBio use **half the cores and half the memory**; `--max-cpu 4` / `--max-cpu 75%` and `--max-ram 8G` / `--max-ram 50%` change it (or `SPACEBIO_SATELLITE_MAX_CPU` / `SPACEBIO_SATELLITE_MAX_RAM`).
* **Each claim carries that budget**, rounded to whole numbers and with nothing that identifies the machine, so the server only offers work the computer can do. When everything it could offer needs more, the run says what is missing (for example "chat/1: needs 12 GB of memory") instead of waiting silently.
* **Threads follow the budget.** `OMP_NUM_THREADS` and the BLAS / Accelerate / MKL equivalents (and PyTorch, when loaded) are capped to the cores you allow, and with `--chat` Ollama is told the same through `num_thread`.
* **Your own work comes first.** The program runs at a lower priority (`--no-nice` to turn it off) and a laptop on battery waits until it is plugged in (`--allow-battery` to work anyway).
* **The processing you lend is counted.** Each claim also carries the computer's own cores and memory (whole numbers); each batch carries the processor time the program used for it (`cpu_seconds`), and each `--chat` answer the tokens Ollama read and wrote. SpaceBio keeps one record per finished task, so it can count the hours each person and each computer lent.
* `status` shows the machine, the budget, which kinds of work it can run, and what all your computers lent so far (`--json`: `machine`, `can_run`, `processing`).
* `privacy` lists all of this among what is sent and kept.

## 0.3.0 (2026-12-15)

Contract v1, additive kind `chat/1`.

* **`run --chat` / `--chat-only`: write for SpaceBio with your local model.** On an administrator's computer, the program also takes language-model work: SpaceBio sends the exact Ollama request for a video or post script, the program runs it on the Ollama of this computer and sends the text back; SpaceBio checks it before anything is used. It only talks to Ollama on 127.0.0.1 / localhost (`--ollama`), only runs the models you allow (`--model`, default `gemma3:12b`), and refuses anything else. `--chat-only` does no paper searches and asks for work every few seconds, so keep it running while SpaceBio's jobs need scripts.

## 0.2.0 (2026-11-24)

Still contract v1 (`harvest/1`, `paper/1`); works with servers that do not ask for approval, exactly as before.

* **`contributions`: what you added.** Lists the papers your work put into SpaceBio, newest first, with title, journal, link and points; `--new` / `--completed` filter, `--limit` / `--page` page through (`--json` for scripts). The same list is on the website, at "What you added" (`/contribute/mine/`), with a CSV download.
* **Approval by an administrator.** When the server requires it, a freshly connected computer waits until an administrator approves it. `login` and `status` say so (and `--json` carries `approval`: `pending` or `approved`), and `run` stops with exit code 4 and a clear hint instead of failing obscurely.
* **No more piling up on a server that is not checking batches.** If the server has not given a verdict for 3 batches in a row, `run` stops with a message saying the problem is on the server's side and that nothing is lost: the batches stay in the outbox and their verdicts are collected on the next run. Before, the program kept harvesting and sending for hours.
* **Searches are exact phrases.** The keyword is searched in quotes, so a task brings the papers that contain it and not whatever shares a few of its words (Europe PMC, PubMed and OpenAlex; the server builds those URLs). Crossref cannot search a phrase, so the program checks it itself: only papers whose title or abstract contain the keyword (whole words, any case) are sent, the line of the run says how many were left out, and it gives up after 3 pages in a row without a match. Before, a Crossref task sent ~1000 papers of which almost all were thrown away by the server.
* **A task is never done twice.** If the server offers a task whose batch was already sent and is still being checked, it is skipped instead of harvested and sent again.
* **A clearer error when the server is the wrong one.** "did not answer with the documented JSON" now names the server, the HTTP status and the content type, and suggests `--server` / `SPACEBIO_SATELLITE_URL`.
* The "still being checked" line now says what it means: the server did not give a verdict within 3 minutes, the batch is safe in the outbox.
* `devtools/mock_core.py`: `--approval-seconds` simulates an administrator who approves after a while.

## 0.1.0 (2026-11-23)

First version. Implements contract v1 (`harvest/1`, `paper/1`).

* Commands: `login` (device flow), `logout`, `status`, `run`, `focus`, `outbox`, `history`, `privacy`, `doctor`, `version`; `--json`, `--quiet`, `--verbose`, `--server`.
* Readers for Europe PMC, PubMed (esearch + efetch), Crossref and OpenAlex, tested against real recorded answers and checked live against the public APIs.
* Token in the OS keyring (explicit opt-in for a private file); settings without secrets.
* Local outbox: batches saved before sending, idempotent resend, verdict collection, history.
* Guarded fetcher: allowed hosts only, https, pacing, redirect and size limits, own API keys per host.
* Graceful handling of busy databases, databases that need an API key (OpenAlex paging), expired leases, a down server, suspension, Ctrl-C.
* `devtools/mock_core.py`: a stand-in core and databases for tests and offline demos.
