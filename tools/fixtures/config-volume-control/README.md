# Public configuration-volume case witness

`case_witness.py` is a **pure semantic verifier** for the seven public synthetic configuration-volume cases. It does not launch a native TrueNAS guest, authenticate an observer, authorize a registry, or approve a private product.

## Image identities are different facts

For **each** `helper` and `probe` role, the caller must supply a separate `image_bindings` object with exactly three values:

| Field | Meaning |
| --- | --- |
| `manifest_digest` | Exact approved OCI manifest descriptor (`sha256:…`) |
| `config_digest` | Exact approved OCI configuration descriptor (`sha256:…`) |
| `runtime_image_id` | Image ID independently observed in the *same target/attempt* |

The two immutable descriptor identities are pinned in `IMAGE_DIGESTS`. For **this exact frozen public control**, the observed runtime image ID must equal **either that role's pinned manifest digest or its pinned config digest**. Do **not** assume they are interchangeable: a Docker/OCI runtime can report one or the other depending on import/pull representation, and the independent witness must match the specific observed value. A valid-looking but unrelated SHA-256 digest, or a digest belonging to the other role, is refused even when the caller and witness agree. A target that returns a third representation remains **HELD** until an explicitly qualified target-profile adapter establishes its provenance; do not silently widen this allowlist.

Example of a **synthetic input shape**, not a trusted observation:

```python
import case_witness as witness

bindings = {
    role: {
        "manifest_digest": manifest,
        "config_digest": config,
        "runtime_image_id": manifest,  # synthetic manifest-style ID
    }
    for role, (manifest, config) in witness.IMAGE_DIGESTS.items()
}
result = witness.verify_cases(provider_rows, independent_rows,
                              image_bindings=bindings)
# result["native_execution_proven"] remains False.
```

The existing coordinator must independently bind these fields to a digest-qualified registry pull, the native queried image ID, matching source/config/layer identities, exact target/profile/guest/namespace and attempt, provider admission and owned cleanup. **This function cannot verify that evidence's origin.** Never take `CASE_WITNESSES_CONSISTENT` as runtime/native/release acceptance.

## Regressions

From this directory, in an isolated Python 3 environment:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_case_witness
```

Tests use synthetic records only: original seven case semantics, both valid Docker ID representations, required bindings, malformed/cross-role/different-attempt-style IDs, and missing/duplicate/extra fields. They do not operate a registry or guest. A new approved runtime/profile requires an explicitly pinned and independently qualified adapter, not an implicit new trust grant.
