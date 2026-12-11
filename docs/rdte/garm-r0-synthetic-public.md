# Public synthetic GARM R0 qualification

This is a **public-safe, standard-library-only RDT&E fixture**. Its JSON observations and image IDs are deliberately fictional. It does not import private source, connect to TrueNAS, inspect Docker, query GitHub registration services, retrieve credentials, or perform a deployment.

The [qualification workflow](../../.github/workflows/qualify-garm-r0-synthetic.yml) runs a bounded 18-case Python negative matrix on the public GitHub-hosted x64 and ARM64 Ubuntu runners, emits a synthetic JSON receipt, independently validates it, and retains short-lived public-safe artifacts. Each job has read-only repository permission and no secrets. A failed job is a source/fixture failure, not a physical TrueNAS failure.

The receipt always declares `native_true_nas_observed=false`, `mutation_performed=false` and `release_authority=false`. Its only successful classification is `SYNTHETIC_CONSISTENCY_NOT_RELEASE_APPROVAL`. The two architecture legs test portability, not native runtime target availability or authority.

The private operational release gate remains separate: an admitted native observer must independently collect a fresh controller GET, GitHub Scale Set GET, owned App/image continuity, and normal TLS verification. This public artifact cannot supply that evidence.
