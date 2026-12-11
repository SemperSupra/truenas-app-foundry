// Package gate is an original public synthetic authorization/effect fixture.
// It is NOT an implementation or translation of a private identity broker.
package gate

import (
 "errors"
 "sync"
)

var (
 ErrDenied = errors.New("synthetic: denied")
 ErrStale = errors.New("synthetic: stale epoch or incarnation")
 ErrWitness = errors.New("synthetic: independent terminal witness missing")
)

type Ticket struct {
 Owner string
 Actor string
 Resource string
 Key string
 Epoch uint64
 Incarnation uint64
 Serial uint64
 ExpiresAt uint64
}

type Entry struct { Ticket Ticket; Done bool }
type Ledger struct {
 mu sync.Mutex
 owner, resource string
 epoch, incarnation, now, next uint64
 entries map[string]*Entry
 effects uint64
}
func New(owner, resource string) *Ledger {
 return &Ledger{owner:owner, resource:resource, epoch:1, incarnation:1, now:10, entries:map[string]*Entry{}}
}
func (g *Ledger) SetTime(now uint64) {g.mu.Lock(); defer g.mu.Unlock(); g.now=now}
func (g *Ledger) Revoke() {g.mu.Lock(); defer g.mu.Unlock(); g.epoch++}
func (g *Ledger) ReplaceResource(resource string) {
 g.mu.Lock(); defer g.mu.Unlock();g.resource=resource;g.incarnation++;g.epoch++
}
func (g *Ledger) Current() (uint64,uint64) {
 g.mu.Lock();defer g.mu.Unlock();return g.epoch,g.incarnation
}
func (g *Ledger) Effects() uint64 {g.mu.Lock();defer g.mu.Unlock();return g.effects}

// Admit binds a caller, owner, resource, time, epoch, incarnation and retry key.
// The caller credential and claim proof are deliberately fictional.
func (g *Ledger) Admit(owner,actor,resource,key string,epoch,incarnation,expiresAt uint64, authorized bool) (Ticket,error) {
 g.mu.Lock();defer g.mu.Unlock()
 if !authorized || owner=="" || actor=="" || owner!=g.owner || resource!=g.resource || key=="" {return Ticket{},ErrDenied}
 if expiresAt<=g.now || epoch!=g.epoch || incarnation!=g.incarnation {return Ticket{},ErrStale}
 if e,ok:=g.entries[key];ok {
  t:=e.Ticket
  if t.Owner!=owner || t.Actor!=actor || t.Resource!=resource || t.Epoch!=epoch || t.Incarnation!=incarnation || t.ExpiresAt!=expiresAt {return Ticket{},ErrDenied}
  return t,nil
 }
 g.next++
 t:=Ticket{Owner:owner,Actor:actor,Resource:resource,Key:key,Epoch:epoch,Incarnation:incarnation,Serial:g.next,ExpiresAt:expiresAt}
 g.entries[key]=&Entry{Ticket:t}
 return t,nil
}

// Commit requires a synthetic independent observer; a locator/string alone
// cannot establish provider terminality. This is purely an abstract oracle.
func (g *Ledger) Commit(t Ticket,terminalWitness bool) (bool,error) {
 g.mu.Lock();defer g.mu.Unlock()
 e,ok:=g.entries[t.Key]
 if !ok || e.Ticket!=t || t.Owner!=g.owner || t.Resource!=g.resource {return false,ErrDenied}
 if e.Done {return false,nil}
 if g.now>=t.ExpiresAt || t.Epoch!=g.epoch || t.Incarnation!=g.incarnation {return false,ErrStale}
 if !terminalWitness {return false,ErrWitness}
 g.effects++
 e.Done=true
 return true,nil
}
