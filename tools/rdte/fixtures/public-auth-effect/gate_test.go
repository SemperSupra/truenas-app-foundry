package gate

import (
 "errors"
 "sync"
 "sync/atomic"
 "testing"
)

func admitted(t *testing.T,g *Ledger) Ticket {
 t.Helper();epoch,inc:=g.Current()
 x,err:=g.Admit("owner-a","actor-a","item-a","retry-a",epoch,inc,20,true)
 if err!=nil {t.Fatal(err)}
 return x
}
func TestOneObservedEffectAndIdempotentReplay(t *testing.T) {
 g:=New("owner-a","item-a")
 ticket:=admitted(t,g)
 for i:=0;i<3;i++ {
  produced,err:=g.Commit(ticket,true)
  if err!=nil {t.Fatal(err)}
  if produced!=(i==0) {t.Fatalf("effect on attempt %d: %v",i,produced)}
 }
 if g.Effects()!=1 {t.Fatal("duplicate external effect")}
}
func TestMissingWitnessFailsClosed(t *testing.T) {
 g:=New("owner-a","item-a")
 ticket:=admitted(t,g)
 if ok,err:=g.Commit(ticket,false);ok||!errors.Is(err,ErrWitness){t.Fatalf("witness false: %v %v",ok,err)}
 if g.Effects()!=0 {t.Fatal("effect without observation")}
 if ok,err:=g.Commit(ticket,true);!ok||err!=nil {t.Fatalf("true witness: %v %v",ok,err)}
}
func TestRevocationBeforeCommitStopsLateEffect(t *testing.T) {
 g:=New("owner-a","item-a")
 ticket:=admitted(t,g)
 g.Revoke()
 if ok,err:=g.Commit(ticket,true);ok||!errors.Is(err,ErrStale) {t.Fatalf("late effect accepted: %v %v",ok,err)}
 if g.Effects()!=0 {t.Fatal("late effect")}
}
func TestNewIncarnationRejectsOldTicket(t *testing.T) {
 g:=New("owner-a","item-a");ticket:=admitted(t,g)
 g.ReplaceResource("item-a")
 if ok,err:=g.Commit(ticket,true);ok||!errors.Is(err,ErrStale){t.Fatalf("old incarnation accepted: %v %v",ok,err)}
}
func TestExpiredGrantStopsEffect(t *testing.T) {
 g:=New("owner-a","item-a");ticket:=admitted(t,g)
 g.SetTime(20)
 if ok,err:=g.Commit(ticket,true);ok||!errors.Is(err,ErrStale){t.Fatalf("expired effect: %v %v",ok,err)}
}
func TestExpiredOrStaleAdmission(t *testing.T) {
 g:=New("owner-a","item-a");epoch,inc:=g.Current()
 for _,tc:=range []struct{name string;ep,rev,exp uint64}{
  {"stale-epoch",0,inc,20},{"stale-incarnation",epoch,0,20},{"expired",epoch,inc,10},
 }{
  t.Run(tc.name,func(t *testing.T){
   if _,err:=g.Admit("owner-a","actor-a","item-a",tc.name,tc.ep,tc.rev,tc.exp,true);!errors.Is(err,ErrStale){t.Fatal(err)}
  })
 }
}
func TestCrossActorReplayAndOwnerMixingDenied(t *testing.T) {
 g:=New("owner-a","item-a")
 original:=admitted(t,g)
 epoch,inc:=g.Current()
 for _,tc:=range []struct{name,owner,actor,resource string;authorized bool}{
  {"foreign-owner","owner-b","actor-a","item-a",true},
  {"foreign-resource","owner-a","actor-a","item-b",true},
  {"other-actor-same-key","owner-a","actor-b","item-a",true},
  {"explicit-revocation","owner-a","actor-a","item-a",false},
 } {
  t.Run(tc.name,func(t *testing.T){
   if _,err:=g.Admit(tc.owner,tc.actor,tc.resource,original.Key,epoch,inc,20,tc.authorized);!errors.Is(err,ErrDenied){t.Fatal(err)}
  })
 }
 if g.Effects()!=0 {t.Fatal("unauthorized effect")}
}
func TestAlteredTicketCannotCommit(t *testing.T){
 g:=New("owner-a","item-a");x:=admitted(t,g);x.Serial++
 if ok,err:=g.Commit(x,true);ok||!errors.Is(err,ErrDenied){t.Fatalf("%v %v",ok,err)}
}
func TestConcurrentDuplicateClaimCommitsExactlyOnce(t *testing.T){
 g:=New("owner-a","item-a")
 var effects atomic.Int64
 var wg sync.WaitGroup
 for i:=0;i<64;i++{
  wg.Add(1);go func(){defer wg.Done()
   epoch,inc:=g.Current()
   x,err:=g.Admit("owner-a","actor-a","item-a","same-key",epoch,inc,20,true)
   if err!=nil {t.Error(err);return}
   ok,err:=g.Commit(x,true)
   if err!=nil {t.Error(err);return}
   if ok {effects.Add(1)}
  }()
 }
 wg.Wait()
 if effects.Load()!=1||g.Effects()!=1 {t.Fatalf("effects=%d/%d",effects.Load(),g.Effects())}
}
func TestAmbiguousObservationNeverBecomesSuccessfulByRetry(t *testing.T){
 g:=New("owner-a","item-a");x:=admitted(t,g)
 for i:=0;i<5;i++ {
  if ok,err:=g.Commit(x,false);ok||!errors.Is(err,ErrWitness) {t.Fatalf("ambiguous %d: %v %v",i,ok,err)}
 }
 if g.Effects()!=0 {t.Fatal("ambiguous operation caused effect")}
}
