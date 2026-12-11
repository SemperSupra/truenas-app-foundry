package witness

import (
 "crypto/ed25519"
 "crypto/sha256"
 "errors"
 "fmt"
 "sync"
 "testing"
)
func fixture() (ed25519.PrivateKey,ed25519.PublicKey,Expected,Observation) {
 seed:=sha256.Sum256([]byte("original-public-synthetic-key-not-for-real-credential-use"))
 private:=ed25519.NewKeyFromSeed(seed[:]);public:=private.Public().(ed25519.PublicKey)
 exp:=Expected{Observer:"independent-observer",Owner:"owner-x",Actor:"agent-x",Resource:"resource-x",
 Grant:"grant-x",Intent:"intent-x",Nonce:"nonce-x",Epoch:7,Incarnation:3,AuthorizationExpires:500}
 observation:=Observation{Observer:exp.Observer,Owner:exp.Owner,Actor:exp.Actor,Resource:exp.Resource,
 Grant:exp.Grant,Intent:exp.Intent,Nonce:exp.Nonce,Epoch:exp.Epoch,Incarnation:exp.Incarnation,
 ObservedAt:100,Outcome:"confirmed_effect",ProviderObject:"opaque-object",EffectVersion:2}
 return private,public,exp,observation
}
func TestValidObservedEffect(t *testing.T) {
 priv,pub,expected,o:=fixture()
 if err:=Verify(pub,expected,SignForTestOnly(priv,o),105,30);err!=nil {t.Fatal(err)}
}
func TestTamperWithoutResigningCannotPromote(t *testing.T) {
 priv,pub,exp,o:=fixture(); signed:=SignForTestOnly(priv,o)
 cases:=map[string]func(*Observation){
 "observer":func(v *Observation){v.Observer="unknown"},
 "owner":func(v *Observation){v.Owner="foreign"},
 "actor":func(v *Observation){v.Actor="foreign"},
 "resource":func(v *Observation){v.Resource="other"},
 "grant":func(v *Observation){v.Grant="other"},
 "intent":func(v *Observation){v.Intent="different"},
 "nonce":func(v *Observation){v.Nonce="reused"},
 "epoch":func(v *Observation){v.Epoch++},
 "incarnation":func(v *Observation){v.Incarnation++},
 "outcome":func(v *Observation){v.Outcome="confirmed_no_effect"},
 "provider":func(v *Observation){v.ProviderObject="fake"},
 "version":func(v *Observation){v.EffectVersion++},
 }
 for name,mutate:=range cases {t.Run(name,func(t *testing.T){
  changed:=signed;mutate(&changed)
  if !errors.Is(Verify(pub,exp,changed,105,30),ErrSignature){t.Fatal("tampered signed observation accepted")}
 })}
}
func TestEvenCorrectlySignedForeignAuthorityIsDenied(t *testing.T) {
 priv,pub,exp,o:=fixture()
 for _,tc:=range []struct{name string;change func(*Observation)}{
  {"actor",func(v *Observation){v.Actor="agent-other"}},
  {"owner",func(v *Observation){v.Owner="owner-other"}},
  {"resource",func(v *Observation){v.Resource="resource-other"}},
  {"grant",func(v *Observation){v.Grant="grant-other"}},
  {"intent",func(v *Observation){v.Intent="intent-other"}},
  {"nonce",func(v *Observation){v.Nonce="nonce-other"}},
  {"epoch",func(v *Observation){v.Epoch++}},
  {"incarnation",func(v *Observation){v.Incarnation++}},
 } {t.Run(tc.name,func(t *testing.T){
  candidate:=o;tc.change(&candidate)
  if !errors.Is(Verify(pub,exp,SignForTestOnly(priv,candidate),105,30),ErrBinding){t.Fatal("wrong authority accepted")}
 })}
}
func TestExpiredOrStaleEvidenceDenied(t *testing.T) {
 priv,pub,exp,o:=fixture()
 for _,tc:=range []struct{name string;now,maxAge uint64;observedAt uint64;expires uint64}{
  {"stale-read",200,30,100,500},
  {"future-read",99,30,100,500},
  {"expired-auth",500,30,499,500},
  {"observer-after-expiry",600,400,501,800},
 } {t.Run(tc.name,func(t *testing.T){
  e:=exp;e.AuthorizationExpires=tc.expires
  x:=o;x.ObservedAt=tc.observedAt
  if !errors.Is(Verify(pub,e,SignForTestOnly(priv,x),tc.now,tc.maxAge),ErrStale){t.Fatal("stale evidence accepted")}
 })}
}
func TestLocatorOrUncertainStatusDoesNotProveTerminalOutcome(t *testing.T) {
 priv,pub,exp,o:=fixture()
 cases:=[]Observation{
  {Outcome:"uncertain",ProviderObject:"locator"},
  {Outcome:"confirmed_effect",ProviderObject:""},
  {Outcome:"confirmed_effect",ProviderObject:"locator",EffectVersion:0},
  {Outcome:"confirmed_no_effect",NoLateEffects:false},
  {Outcome:"confirmed_no_effect",NoLateEffects:true,ProviderObject:"locator"},
  {Outcome:"confirmed_no_effect",NoLateEffects:true,EffectVersion:1},
 }
 for i,c:=range cases {
  x:=o;x.Outcome=c.Outcome;x.ProviderObject=c.ProviderObject;x.EffectVersion=c.EffectVersion;x.NoLateEffects=c.NoLateEffects
  if !errors.Is(Verify(pub,exp,SignForTestOnly(priv,x),105,30),ErrUncertain){t.Fatalf("case %d falsely terminal",i)}
 }
}
func TestConfirmedNoEffectRequiresNoLateBarrier(t *testing.T) {
 priv,pub,exp,o:=fixture()
 o.Outcome="confirmed_no_effect";o.ProviderObject="";o.EffectVersion=0;o.NoLateEffects=true
 if err:=Verify(pub,exp,SignForTestOnly(priv,o),105,30);err!=nil {t.Fatal(err)}
}
func TestWrongObserverKeyRejected(t *testing.T) {
 priv,_,exp,o:=fixture();other:=ed25519.NewKeyFromSeed(make([]byte,32))
 wrong:=other.Public().(ed25519.PublicKey)
 if !errors.Is(Verify(wrong,exp,SignForTestOnly(priv,o),105,30),ErrSignature){t.Fatal("foreign observer key accepted")}
}
func TestFactorialQualificationBoundary(t *testing.T) {
 priv,pub,exp,base:=fixture()
 all,passed:=0,0
 for _,validIssuer:=range []bool{false,true} {
  for _,validEpoch:=range []bool{false,true} {
   for _,validIncarnation:=range []bool{false,true} {
    for _,validFreshness:=range []bool{false,true} {
     for _,terminal:=range []bool{false,true} {
      candidate:=base
      if !validEpoch {candidate.Epoch++}
      if !validIncarnation {candidate.Incarnation++}
      if !validFreshness {candidate.ObservedAt=1}
      if !terminal {candidate.Outcome="uncertain"}
      signed:=SignForTestOnly(priv,candidate)
      if !validIssuer {signed.Signature[0]^=0x40}
      err:=Verify(pub,exp,signed,105,30)
      all++
      if err==nil {passed++}
      expect:=validIssuer&&validEpoch&&validIncarnation&&validFreshness&&terminal
      if (err==nil)!=expect {t.Fatalf("factorial cell %d expected=%v error=%v",all,expect,err)}
     }
    }
   }
  }
 }
 if all!=32||passed!=1 {t.Fatalf("factorial cells %d passed %d",all,passed)}
 t.Logf("32 independent synthetic combinations; exactly one complete attested case")
}
func TestConcurrentReadOnlyVerificationRace(t *testing.T) {
 priv,pub,exp,o:=fixture();signed:=SignForTestOnly(priv,o)
 var wg sync.WaitGroup
 errs:=make(chan error,64)
 for i:=0;i<64;i++ {wg.Add(1);go func(){defer wg.Done();errs<-Verify(pub,exp,signed,105,30)}()}
 wg.Wait();close(errs)
 for err:=range errs {if err!=nil {t.Fatal(fmt.Errorf("concurrent verifier: %w",err))}}
}
