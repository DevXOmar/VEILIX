# BankBench

BankBench is an independently generated synthetic relational benchmark. Each edition contains nine tables and three separate splits. The partitions have disjoint key spaces and independently seeded names. Use the train split for development, validation for threshold selection, and test for reporting. The challenge records change obfuscated column names and multilingual template families between partitions. The dataset does not model real-world identity or payment distributions.

| Edition | Customers | KYC | Accounts | Cards | Transactions | Beneficiaries | Tickets | Loans | Branches |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Smoke | 24 | 24 | 36 | 18 | 120 | 12 | 12 | 9 | 9 |
| Standard | 10,000 | 10,000 | 15,000 | 8,000 | 100,000 | 4,000 | 2,000 | 1,000 | 100 |
| Large | 50,000 | 50,000 | 75,000 | 40,000 | 1,000,000 | 20,000 | 10,000 | 5,000 | 400 |
| Stress | 100,000 | 100,000 | 150,000 | 80,000 | 5,000,000 | 40,000 | 20,000 | 10,000 | 800 |

Generation keeps the source fixtures offline and processes shards of up to 25,000 rows. Release verification checks data types, shard hashes, row counts, PK/FK integrity, partition boundaries, identifier namespaces and account arithmetic. The publication gate also regenerates each observed row from the pinned specification. A failed shard can be regenerated independently.

The data uses integer minor units, reversible debit/credit pairs, existing payment channel names and fictional names, addresses and branches. PII-like sentinels and reserved non-routable email addresses keep the published rows outside operational identifier formats. Positive checksum cases belong to isolated validator tests. Relational challenges, text spans, column labels, relationships and query-policy expectations are distinct configurations. Defence benchmarks should account for low diversity in some text families and the limited semantic variety of simulated payment activity.

## Reproduce

```sh
uv run veilix dataset generate standard --provenance docs/bankbench/sources.json
uv run veilix dataset generate large --provenance docs/bankbench/sources.json
uv run veilix dataset verify standard --reproducible
uv run veilix dataset provision standard test --sqlite-path data/standard-test.sqlite
```

Set `VEILIX_PROVISION_URL` to a PostgreSQL owner URL and pass `--schema` to load into a new schema. Grant the runtime reader access afterward. The application never provisions BankBench on startup.

The [source inventory](sources.json) contains exact Hub revisions, file sizes, card hashes, observed viewer schemas, counts and disposition. No upstream data rows are part of the release. AgamiAI's statement viewer exposed the schema while the size endpoint reported zero. The OpenPII card explicitly grants CC BY 4.0 while its pinned Hub metadata says `other`. Record both. Use OpenPII and IndiaPII-Bench as independent evaluation sources only. The Russian banking candidate is gated and its license could not be verified.

The original BankBench dataset is released under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) with credit to Perhaps.v4. The software and any external references retain their separate terms.

## Publication

The intended destination is `ShaikOmar97/VEILIX-BankBench`. The authenticated credential is read-only and the Hub repository could not be created. The validated local release is ready to stage when a write-capable credential is available.

Authenticate using the Hugging Face CLI interactively and run:

```sh
uv run hf auth login
uv run veilix dataset publish --folder data/bankbench --public
```

If `HF_TOKEN` still supplies a read-only credential, unset it in that shell before using the interactive credential. The publisher creates a private staging repository, verifies the uploaded inventory and checks streaming loads before changing visibility. Set `HF_DATASET_REPO` only when publishing to an explicitly authorized alternate repository.
