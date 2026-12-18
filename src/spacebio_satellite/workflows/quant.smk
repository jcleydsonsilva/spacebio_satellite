# quant/1: gene counts of one sequencing run with Salmon. quant/2 (config trim: true): fastp first trims adapters and low-quality bases and writes
# the reads QC report, and Salmon reads what fastp kept (written compressed in the run's temporary folder, deleted after). Shipped inside spacebio-satellite: SpaceBio names this workflow, it cannot send one.
#
# The program has already downloaded and checked every input (reference files by SHA-256, reads by md5) before this runs.
# config: ref_dir, transcripts (local .fa.gz files), out, threads, salmon_args, and either
#   reads: the named pipes (or files) the reads stream through (one file single-end, two paired-end), or
#   sra: a checked .sra file and layout (SINGLE or PAIRED), turned into FASTQ by fasterq-dump in a temporary folder.
import gzip

REF = config["ref_dir"]
OUT = config["out"]
THREADS = int(config.get("threads", 1))
TRIM = bool(config.get("trim"))


def reads_in():
    if config.get("sra"):
        return [f"{OUT}/fastq/run_1.fastq", f"{OUT}/fastq/run_2.fastq"] if config["layout"] == "PAIRED" else [f"{OUT}/fastq/run.fastq"]
    return list(config["reads"])


def reads_args(files):
    return f"-1 {files[0]} -2 {files[1]}" if len(files) == 2 else f"-r {files[0]}"


rule all:
    input: f"{OUT}/salmon/quant.genes.sf"


rule tx2gene:
    input: config["transcripts"]
    output: f"{REF}/tx2gene.tsv"
    run:
        with open(output[0], "w") as out:
            for path in input:
                with gzip.open(path, "rt") as fh:
                    for line in fh:
                        if line.startswith(">"):
                            parts = line[1:].split()
                            gene = next((p[5:] for p in parts[1:] if p.startswith("gene:")), parts[0])
                            out.write(f"{parts[0]}\t{gene}\n")


rule index:
    input: config["transcripts"]
    output: directory(f"{REF}/index"), touch(f"{REF}/index.done")
    threads: THREADS
    shell: "cat {input} > {REF}/transcripts.fa.gz && salmon index -t {REF}/transcripts.fa.gz -i {output[0]} -p {threads} -q && rm {REF}/transcripts.fa.gz"


rule fasterq:
    input: config.get("sra") or []
    output: [f"{OUT}/fastq/run_1.fastq", f"{OUT}/fastq/run_2.fastq"] if config.get("layout") == "PAIRED" else [f"{OUT}/fastq/run.fastq"]
    threads: THREADS
    shell: "fasterq-dump --split-3 --threads {threads} --outdir {OUT}/fastq --temp {OUT}/fastq-tmp {input}"


QUANT_OUT = [f"{OUT}/salmon/quant.genes.sf", f"{OUT}/salmon/aux_info/meta_info.json", f"{OUT}/salmon/lib_format_counts.json"]
SALMON = "salmon quant -i {REF}/index {params.args} -p {threads} -g {input.tx2gene} -o {OUT}/salmon -q --no-progress"


def fastp_args(files):
    """fastp reads the run from its standard input: it opens a named file twice (a first look, then the reading), which a named pipe cannot
    give. Paired-end, the two mates reach it as one stream, one after the other (``--interleaved_in``): each record is joined on one line
    by ``paste`` with a byte no FASTQ holds (\\x01) and split again by ``tr``."""
    unzip = lambda f: f"gzip -cdf < {f}"   # from standard input: gzip refuses a named pipe given by name
    if len(files) == 2:
        line = lambda f: f"<({unzip(f)} | paste -d $'\\x01' - - - -)"
        return (f"paste -d $'\\x01' {line(files[0])} {line(files[1])} | tr '\\001' '\\n' | "
                f"fastp --stdin --interleaved_in -o {OUT}/trimmed_1.fq.gz -O {OUT}/trimmed_2.fq.gz --detect_adapter_for_pe")
    # single-end, fastp guesses no adapter from standard input: it is given the start of Illumina's TruSeq adapter, the common one
    return f"{unzip(files[0])} | fastp --stdin -o {OUT}/trimmed_1.fq.gz --adapter_sequence AGATCGGAAGAGC"


def trimmed(files):
    return [f"{OUT}/trimmed_1.fq.gz", f"{OUT}/trimmed_2.fq.gz"] if len(files) == 2 else [f"{OUT}/trimmed_1.fq.gz"]


if TRIM:
    # What fastp keeps is written compressed (-z 1) in the run's temporary folder, read by Salmon, then deleted: about as much room as the
    # download for the length of the run. Streaming it to Salmon through two named pipes cannot work: fastp writes each mate's file in large
    # blocks and Salmon reads the two in step, so each ends up waiting for the other (Salmon has no interleaved input).
    rule quant:
        input: done=f"{REF}/index.done", tx2gene=f"{REF}/tx2gene.tsv", reads=reads_in()
        output: *QUANT_OUT, f"{OUT}/fastp.json", f"{OUT}/fastp.html"
        threads: THREADS
        params: args=" ".join(config.get("salmon_args") or ["--libType", "A"]),
                fastp=lambda wildcards, input: fastp_args(list(input.reads)),
                trimmed=lambda wildcards, input: " ".join(trimmed(list(input.reads))),
                reads=lambda wildcards, input: reads_args(trimmed(list(input.reads))),
                fastp_threads=min(16, max(1, THREADS))
        shell: "{params.fastp} -w {params.fastp_threads} -z 1 -j {OUT}/fastp.json -h {OUT}/fastp.html -R 'SpaceBio quant/2' 2> {OUT}/fastp.log "
               "|| {{ tail -5 {OUT}/fastp.log >&2; exit 1; }}; "
               + SALMON + " {params.reads} && rm -f {params.trimmed}"
else:
    rule quant:
        input: done=f"{REF}/index.done", tx2gene=f"{REF}/tx2gene.tsv", reads=reads_in()
        output: QUANT_OUT
        threads: THREADS
        params: args=" ".join(config.get("salmon_args") or ["--libType", "A"]), reads=lambda wildcards, input: reads_args(list(input.reads))
        shell: SALMON + " {params.reads}"
