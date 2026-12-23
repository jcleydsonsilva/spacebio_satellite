"""SpaceBio Satellite: a command-line client that lends a little of your computer to SpaceBio.

It asks the SpaceBio core for a small task (a keyword, a database, a window of dates), runs it against the public scientific
databases from YOUR computer, and sends the paper records back. The core never trusts it: it verifies a sample of every batch.
The contract between the two is ``docs/CONTRACT.md``.
"""

__version__ = "0.7.1"
API_MAJOR = "1"                    # the contract's major version this client speaks (``/api/satellite/v1/``)
TASK_KINDS = ("harvest/1",)        # what this client can run; sent to the core as ``capabilities``
RECORD_SCHEMAS = ("paper/1",)
CHAT_KIND = "chat/1"               # language-model work on your local Ollama (``run --chat``; administrators' computers only)
COLLECT_KIND = "fetch/2"           # requests of SpaceBio's weekly collections (OSDR, GEO, grants...); on with fetch, ``run --no-fetch`` turns both off
COLLECT3_KIND = "fetch/3"          # offered beside fetch/2: this program also asks EMBL-EBI (PRIDE Archive) and ProteomeXchange; the tasks it brings are fetch/2 tasks
FETCH_KIND = "fetch/1"             # slow requests to a rate-limited public API (astronauts' flights); on by default, ``run --no-fetch`` turns it off
NER_KIND = "ner/1"                 # genes, species, drugs and diseases in papers (needs the [entities] extra; ``run --no-entities`` turns it off)
DE_KIND = "de/1"                   # gene expression comparisons of a study (needs the [expression] extra; ``run --no-expression`` turns it off)
METAGENOME_KIND = "metagenome/1"   # MetaPhlAn profile of one shotgun sample of a study that published only its reads (``run --metagenome``: 24 GB of memory)
ISOLATE_KIND = "isolate/1"         # Bakta annotation and AMRFinderPlus resistance genes of one assembled isolate genome (``run --isolates``: 4 GB of memory)
ASSEMBLE_KIND = "assemble/1"       # contigs of an isolate studied only as raw reads (fastp and SPAdes --isolate; ``run --assemble``: 12 GB of memory, hours of work)
CHIPSEQ2_KIND = "chipseq/2"        # the same, with bowtie2 --sensitive for long reads and reads from NCBI (.sra, fasterq-dump)
CHIPSEQ_KIND = "chipseq/1"         # where the fragments of one ChIP-seq, CUT&RUN or CUT&Tag run lie on the genome (fastp and bowtie2; ``run --chipseq``: 8 GB of memory)
METHYL_KIND = "methyl/1"           # methylated and unmethylated reads of every CpG of one bisulfite sequencing run (Trim Galore and Bismark; ``run --methylation``: 16 GB of memory)
PROTEOME_KIND = "proteome/1"       # the proteins of one study from its mass spectrometry raw files (Sage and MS2Rescore; ``run --proteomics``: 16 GB of memory)
METABOLOME_KIND = "metabolome/1"   # the features (metabolites) of one LC-MS study from its files (OpenMS and MassBank; ``run --metabolomics``: 8 GB of memory)
SINGLECELL_KIND = "singlecell/1"  # the cell types of one single-cell study from its published count matrices (scanpy; ``run --single-cell``: 12 GB of memory)
MIRNA_KIND = "mirna/1"             # counts of the microRNAs of one small RNA-seq sample (fastp and matching to miRBase; ``run --mirna``: 4 GB of memory)
KRAKEN_KIND = "kraken/1"           # Kraken2 report of the same samples, for computers with less memory (``run --kraken``: 12 GB of memory)
AMPLICON_KIND = "amplicon/1"       # 16S/ITS tables of a study that published only its reads (DADA2 + IDTAXA; ``run --amplicon`` turns it on: large downloads)
QUANT_KIND = "quant/1"             # gene counts of one run of a study that published only its reads (Salmon; ``run --raw-reads`` turns it on: large downloads)
VECTOR_KIND = "embed/1"            # meaning-search vectors of papers (needs the [vectors] extra; ``run --no-vectors`` turns it off)
