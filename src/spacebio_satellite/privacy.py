"""What leaves your computer. This text mirrors section 9 of docs/CONTRACT.md and is shown by ``spacebio-satellite privacy``."""

SENT = [
    "the access token (so SpaceBio knows which device sent the work)",
    "public paper records found in public databases (title, abstract, authors, journal, year, language, DOI or PubMed ID, full-text links)",
    "this program's name and version, and your operating system family (for example 'Darwin' or 'Linux')",
    "the device label you typed at login (for example 'Home laptop')",
    ("when you log in (0.5.0 and later) and with each request for work (0.4.0 and later), in whole numbers: the budget you allow (the cores and gigabytes of memory the work may use), "
     "this computer's own cores and gigabytes of memory, the free gigabytes on the disk that holds the program's data, and the kind of graphics "
     "acceleration ('mps', 'cuda' or 'none'), so SpaceBio only offers work this computer can do and can count the processing you lend; at login also the kinds of work this program can run"),
    ("with each batch or answer (0.4.0 and later): how long it took, the processor time this program used for it and, for --chat, how many "
     "tokens the model read and wrote"),
    ("only when the optional [vectors] part is installed (0.5.0 and later; --no-vectors turns it off): the meaning-search vectors this computer "
     "computed for the public paper abstracts SpaceBio sent (768 numbers per paper), how long it took and the processor time used"),
    ("only when the optional [entities] part is installed (0.5.0 and later; --no-entities turns it off): the mentions of genes, species, drugs "
     "and diseases this computer found in the public paper abstracts SpaceBio sent (their text and the models' scores), how long it took and the "
     "processor time used"),
    ("only when the optional [expression] part is installed (0.5.0 and later; --no-expression turns it off): the gene expression results this "
     "computer computed from a public counts table (one row of numbers per gene and comparison), the table's checksum, how long it took and the "
     "processor time used"),
    ("for slow requests to a rate-limited public API (0.5.0 and later; --no-fetch turns it off): the public answers this computer fetched from "
     "the hosts written into this program (Launch Library 2, for astronauts' flights), how long it took and the processor time used"),
    ("for the requests of SpaceBio's weekly collections (0.5.1 and later; --no-fetch turns it off): the public answers this computer received from "
     "the research databases written into this program (NASA OSDR, NCBI, the PRIDE Archive and Europe PMC at EMBL-EBI, ProteomeXchange, Grants.gov, USAspending, Crossref, DataCite, Wikidata), how long it took and the processor time used"),
    ("only with run --chat or --chat-only (SpaceBio's administrators' computers): the text your local language model (Ollama) wrote for the request "
     "SpaceBio sent, which is built from public SpaceBio records, and how long it took"),
]
NOT_SENT = [
    ("your IP address is not kept with your account or your contributions (like any website, SpaceBio's servers and the protection layer in front of them see it "
     "while answering, and the counters that limit abuse hold it for at most an hour)"),
    "no file names, folders, other programs, user name or host name",
    "nothing that identifies the machine: no model, serial number, processor name or exact memory size, and not whether it runs on battery",
    "no API keys of yours (they are only added to requests that go straight to the public databases)",
    "your personal e-mail (the databases only ever see the PROJECT's contact address, taken from the task)",
]
STAYS = [
    "the access token, in your system keyring or in a private file",
    "the program works until you press Ctrl-C or reach the limit you set (--for, --max-tasks); SpaceBio never starts it for you",
]
KEPT = [
    "for each computer: its name, the program version, the system family, the last machine and budget it sent, when it was last used and a one-way fingerprint of the token (never the token itself)",
    "for each finished task: its time, its processor time, the machine and budget it ran on and what it produced, to count the processing you lent (deleted with your contribution data)",
    "the batches you send are deleted once checked; only counts are kept. Your papers and points are linked to your account",
]
DATABASES = (
    "The public databases (Europe PMC, PubMed, Crossref, OpenAlex) DO see your IP address when this program contacts them "
    "directly, exactly as when you open their websites."
)
CONTROL = [
    "Contributing is opt-in per account, separate from the browser contributions, and you can withdraw at any time on the SpaceBio website.",
    "Withdrawing consent disconnects every computer at once. 'Delete my contribution data' also removes your profile, points and submissions. The papers stay: they are public records.",
    "Three strikes (records that do not match the source) switch contributions off for your whole account, browser included.",
    "This program only ever adds records. It cannot delete, merge or edit anything, and it never posts anything anywhere.",
    ("With --chat, it only talks to the Ollama on this computer and only runs the models you allow (--model); SpaceBio checks every answer before "
     "anything it writes is used, and you can stop at any time."),
    ("By default the work uses at most half the cores and half the memory, runs at a lower priority than your own programs and waits while a laptop "
     "is on battery: --max-cpu, --max-ram, --no-nice and --allow-battery change that."),
    ("With the [vectors] part, it only runs the one model and revision written into this program (it refuses any other, so SpaceBio cannot make it "
     "download anything else); SpaceBio re-computes a sample of the vectors, and one that does not agree counts a strike."),
    ("With the [entities] part, it only runs the seven models and revisions written into this program (it refuses any other); SpaceBio reads a "
     "sample of the papers again, and a reading that does not agree counts a strike."),
    ("With the [expression] part, it downloads only the counts table the task names, only from the allowed public hosts (NASA OSDR, NCBI GEO), "
     "within a size limit, and deletes it when the task ends; it runs only pydeseq2 0.4.12, and SpaceBio re-computes a sample of the comparisons."),
    "Run with --dry-run to see exactly what would be sent, without sending it.",
]


def render() -> list[str]:
    lines = ["WHAT LEAVES YOUR COMPUTER", "", "Sent to SpaceBio:"]
    lines += [f"  - {item}" for item in SENT]
    lines += ["", "Stays on your computer:"] + [f"  - {item}" for item in STAYS]
    lines += ["", "Kept by SpaceBio:"] + [f"  - {item}" for item in KEPT]
    lines += ["", "NOT sent:"] + [f"  - {item}" for item in NOT_SENT]
    lines += ["", DATABASES, "", "You stay in control:"] + [f"  - {item}" for item in CONTROL]
    return lines
