// Package witness is an original public synthetic protocol experiment.
// It is NOT a credential provider, authority broker, or real attestation scheme.
package witness

import (
 "crypto/ed25519"
 "encoding/json"
 "errors"
)

var (
 ErrSignature = errors.New("synthetic: untrusted observation signature")
 ErrBinding = errors.New("synthetic: observation is bound to another authority or effect")
 ErrStale = errors.New("synthetic: stale observation or expired authority")
 ErrUncertain = errors.New("synthetic: terminal provider outcome not established")
)

type Expected struct {
 Observer string
 Owner string
 Actor string
 Resource string
 Grant string
 Intent string
 Nonce string
 Epoch uint64
 Incarnation uint64
 AuthorizationExpires uint64
}
type Observation struct {
 Observer string `json:"observer"`
 Owner string `json:"owner"`
 Actor string `json:"actor"`
 Resource string `json:"resource"`
 Grant string `json:"grant"`
 Intent string `json:"intent"`
 Nonce string `json:"nonce"`
 Epoch uint64 `json:"epoch"`
 Incarnation uint64 `json:"incarnation"`
 ObservedAt uint64 `json:"observed_at"`
 Outcome string `json:"outcome"`
 ProviderObject string `json:"provider_object"`
 EffectVersion uint64 `json:"effect_version"`
 NoLateEffects bool `json:"no_late_effects"`
 Signature []byte `json:"signature,omitempty"`
}
func payload(o Observation) []byte {
 o.Signature=nil
 b,_:=json.Marshal(o) // Struct-only, deterministic; no user-controlled map ordering.
 return append([]byte("public-causal-witness/v1\n"),b...)
}
func SignForTestOnly(key ed25519.PrivateKey,o Observation) Observation {
 o.Signature=ed25519.Sign(key,payload(o));return o
}
// Verify only checks a synthetic receipt's signature, binding, freshness and
// terminal classification. Actual provider truth must be observed separately.
func Verify(pub ed25519.PublicKey,e Expected,o Observation,now,maxAge uint64) error {
 if len(pub)!=ed25519.PublicKeySize||!ed25519.Verify(pub,payload(o),o.Signature) {return ErrSignature}
 if e.Observer==""||e.Owner==""||e.Actor==""||e.Resource==""||e.Grant==""||e.Intent==""||e.Nonce==""||
    o.Observer!=e.Observer||o.Owner!=e.Owner||o.Actor!=e.Actor||o.Resource!=e.Resource||
    o.Grant!=e.Grant||o.Intent!=e.Intent||o.Nonce!=e.Nonce||
    o.Epoch!=e.Epoch||o.Incarnation!=e.Incarnation {return ErrBinding}
 if e.AuthorizationExpires==0||now>=e.AuthorizationExpires||o.ObservedAt>now||
    now-o.ObservedAt>maxAge||o.ObservedAt>=e.AuthorizationExpires {return ErrStale}
 switch o.Outcome {
 case "confirmed_effect":
   if o.ProviderObject==""||o.EffectVersion==0 {return ErrUncertain}
 case "confirmed_no_effect":
   if !o.NoLateEffects||o.ProviderObject!=""||o.EffectVersion!=0 {return ErrUncertain}
 default:
   return ErrUncertain
 }
 return nil
}
