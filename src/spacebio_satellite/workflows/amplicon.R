# ASVs, counts and taxonomy of one amplicon study (one target), the way NASA GeneLab's amplicon pipeline makes them: DADA2 (filter,
# learn the error model from the whole run, denoise, merge the mates, drop chimeras), then DECIPHER's IDTAXA against SILVA (16S) or UNITE (ITS).
# Run by spacebio_satellite/amplicon.py (task kind amplicon/1); the same script runs on the SpaceBio core (microbiome/amplicon.R):
#   Rscript amplicon.R <manifest.tsv> <out dir> <training set .RData> <threads> <truncLen R1> <truncLen R2> <maxEE R1> <maxEE R2>
# manifest: sample, r1, r2 (r2 empty for single-end), reads already rid of their primers. Writes into <out dir>:
#   taxonomy-and-counts.tsv (ASV_ID, ranks, one column per sample), ASVs.fasta, read-count-tracking.tsv, versions.txt
suppressPackageStartupMessages({ library(dada2); library(DECIPHER) })
args <- commandArgs(trailingOnly = TRUE)
manifest <- read.delim(args[1], stringsAsFactors = FALSE, colClasses = "character")
out <- args[2]; trainset <- args[3]; threads <- as.integer(args[4])
trunc <- as.integer(args[5:6]); max_ee <- as.numeric(args[7:8])
set.seed(1)
paired <- all(nzchar(manifest$r2))
n <- nrow(manifest)
dir.create(file.path(out, "filtered"), recursive = TRUE, showWarnings = FALSE)
f1 <- file.path(out, "filtered", sprintf("s%04d_R1.fq.gz", seq_len(n)))
f2 <- file.path(out, "filtered", sprintf("s%04d_R2.fq.gz", seq_len(n)))

if (paired) {
  kept <- filterAndTrim(manifest$r1, f1, manifest$r2, f2, truncLen = trunc, maxN = 0, maxEE = max_ee, truncQ = 2, minLen = 50,
                        rm.phix = TRUE, compress = TRUE, multithread = threads)
} else {
  kept <- filterAndTrim(manifest$r1, f1, truncLen = trunc[1], maxN = 0, maxEE = max_ee[1], truncQ = 2, minLen = 50,
                        rm.phix = TRUE, compress = TRUE, multithread = threads)
}
ok <- kept[, 2] > 0 & file.exists(f1)
as_list <- function(x, names) { if (inherits(x, "dada") || is.data.frame(x)) x <- list(x); names(x) <- names; x }
samples <- manifest$sample[ok]
err1 <- learnErrors(f1[ok], multithread = threads, nbases = 1e8, verbose = 0)
dada1 <- as_list(dada(f1[ok], err = err1, multithread = threads, verbose = 0), samples)
if (paired) {
  err2 <- learnErrors(f2[ok], multithread = threads, nbases = 1e8, verbose = 0)
  dada2r <- as_list(dada(f2[ok], err = err2, multithread = threads, verbose = 0), samples)
  merged <- as_list(mergePairs(dada1, f1[ok], dada2r, f2[ok], verbose = FALSE), samples)
  seqtab <- makeSequenceTable(merged)
} else {
  seqtab <- makeSequenceTable(dada1)
}
nochim <- removeBimeraDenovo(seqtab, method = "consensus", multithread = threads, verbose = FALSE)
nochim <- nochim[, order(-colSums(nochim)), drop = FALSE]

# reads kept at each step
reads <- function(x) sum(getUniques(x))
track <- data.frame(sample = manifest$sample, starting_reads = kept[, 1], dada2_filtered = kept[, 2], check.names = FALSE)
track$dada2_denoised_F <- 0; track$dada2_chimera_removed <- 0
track$dada2_denoised_F[ok] <- sapply(dada1, reads)
if (paired) {
  track$dada2_denoised_R <- 0; track$dada2_merged <- 0
  track$dada2_denoised_R[ok] <- sapply(dada2r, reads)
  track$dada2_merged[ok] <- sapply(merged, reads)
}
track$dada2_chimera_removed[match(rownames(nochim), track$sample)] <- rowSums(nochim)
track$final_perc_reads_retained <- round(100 * track$dada2_chimera_removed / pmax(track$starting_reads, 1), 1)
track <- track[, c(setdiff(names(track), c("dada2_chimera_removed", "final_perc_reads_retained")), "dada2_chimera_removed", "final_perc_reads_retained")]
write.table(track, file.path(out, "read-count-tracking.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)

# taxonomy: IDTAXA, confidence 50 as GeneLab does; a rank below the threshold stays unassigned
asv <- paste0("ASV_", seq_len(ncol(nochim)))
writeXStringSet(setNames(DNAStringSet(colnames(nochim)), asv), file.path(out, "ASVs.fasta"), width = 10000)
load(trainset)                                                    # -> trainingSet
ids <- IdTaxa(DNAStringSet(colnames(nochim)), trainingSet, strand = "both", threshold = 50, processors = threads, verbose = FALSE)
ranks <- c("domain", "kingdom", "phylum", "class", "order", "family", "genus", "species")
tax <- t(sapply(ids, function(x) {
  r <- setNames(rep(NA_character_, length(ranks)), ranks)
  keep <- !is.na(x$rank) & x$rank %in% ranks & !grepl("^unclassified", x$taxon)
  r[x$rank[keep]] <- x$taxon[keep]
  r
}))
if (is.null(dim(tax))) tax <- matrix(tax, nrow = 1, dimnames = list(NULL, ranks))
used <- ranks[colSums(!is.na(tax)) > 0 | ranks %in% c("domain", "phylum", "class", "order", "family", "genus")]
counts <- t(nochim)
table <- data.frame(ASV_ID = asv, tax[, used, drop = FALSE], counts, check.names = FALSE, stringsAsFactors = FALSE)
table[is.na(table)] <- "NA"
write.table(table, file.path(out, "taxonomy-and-counts.tsv"), sep = "\t", quote = FALSE, row.names = FALSE)
writeLines(c(paste("R", getRversion()), paste("dada2", packageVersion("dada2")), paste("DECIPHER", packageVersion("DECIPHER")),
             paste("training set", basename(trainset)), paste("truncLen", paste(trunc, collapse = ",")), paste("maxEE", paste(max_ee, collapse = ","))),
           file.path(out, "versions.txt"))
