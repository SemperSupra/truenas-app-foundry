# Public synthetic GARM R0 qualification

This is a **public-safe, standard-library-only RDT&E fixture**. Its JSON observations and image IDs are deliberately fictional. It does not import private source, connect to TrueNAS, inspect Docker, query GitHub registration services, retrieve credentials, or perform a deployment.

The [qualification workflow](../../.github/workflows/qualify-garm-r0-synthetic.yml) runs a bounded 18-case Python negative matrix on the public GitHub-hosted x64 and ARM64 Ubuntu runners, emits a synthetic JSON receipt, independently validates it, and retains short-lived public-safe artifacts. Each job has read-only repository permission and no secrets. A failed job is a source/fixture failure, not a physical TrueNAS failure.

The receipt always declares `native_true_nas_observed=false`, `mutation_performed=false` and `release_authority=false`. Its only successful classification is `SYNTHETIC_CONSISTENCY_NOT_RELEASE_APPROVAL`. The two architecture legs test portability, not native runtime target availability or authority.

The private operational release gate remains separate: an admitted native observer must independently collect a fresh controller GET, GitHub Scale Set GET, owned App/image continuity, and normal TLS verification. This public artifact cannot supply that evidence.

## Public hosted real-Docker inspection workcell

A separate direct [GitHub-hosted Docker RDT&E workflow](../../.github/workflows/qualify-garm-r0-docker.yml) tests the **actual Docker Engine**, unlike the fictional R0 JSON cases. The new `garm_r0_docker_native.py` adapter uses fixed read-only Docker inspect templates against a single disposable, unprivileged, network-isolated public Alpine container. The workflow pulls the public Alpine 3.21 image, immediately resolves one immutable repository digest inside the ephemeral job, starts the container with no network, read-only filesystem, no Linux capabilities, non-root UID, and bounded CPU/memory/PIDs, and proves its running container config-image ID matches the local image's reported `RepoDigests`. It rechecks the same container after the image lookup, writes a minimized public receipt, and verifies that receipt independently. Job cleanup removes the temporary container.

This is an **image metadata semantics** test, not a software supply-chain attestation. The Alpine tag is merely the disposable source for the test; its digest is bound and recorded per execution, not assumed stable between runs. The Docker config digest and registry manifest digest are different identifiers. The ephemeral host's Docker metadata is not evidence that the TrueNAS appliance is running any particular image, nor proof of registry signature verification or authorization to mutate TrueNAS. CI uses public GitHub-hosted Ubuntu x64/ARM64 workers with read-only repository permissions and no production credentials.

Local unit tests are fully mocked and exercise native command ordering, immutable reference validation, container continuity, RepoDigest membership, time bounds, strict minimized receipts, and secret-bearing native error suppression. This workflow deliberately does **not** import or publish the protected Foundry native observer implementation or its failure corpus.
