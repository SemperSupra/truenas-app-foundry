// Public fixture only. Two independently generated software signers model an
// approval boundary, NOT actual MFA hardware, WebAuthn, HLIB or an HSM.
package privacyfixture

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"sync"
	"testing"
)

type intent struct {
	Instance string
	Operation string
	Revision uint64
	Envelope [32]byte
	Challenge string
	Expires int64
}
func intentBytes(i intent) []byte {
	b,_:=json.Marshal(i)
	return append([]byte("public-fixture/key-approval/v1\x00"),b...)
}
type broker struct {
	mu sync.Mutex
	key []byte
	owner,approval,issuer ed25519.PublicKey
	instance,release string
	policy uint64
	now int64 // controlled test clock
	pending map[string]intent
	effects int
}
func (b *broker) issue(blob []byte) intent {
	b.mu.Lock();defer b.mu.Unlock()
	i:=intent{b.instance,"read-config",b.policy,sha256.Sum256(blob),hex.EncodeToString(randomBytes(24)),b.now+30}
	b.pending[i.Challenge]=i
	return i
}
func (b *broker) use(i intent,blob,first,second []byte) (descriptor,error) {
	b.mu.Lock();defer b.mu.Unlock()
	var zero descriptor
	fail:=errors.New("key operation refused")
	expected,exists:=b.pending[i.Challenge]
	if !exists || expected!=i || i.Instance!=b.instance || i.Operation!="read-config" ||
		i.Revision!=b.policy || i.Expires<=b.now || i.Envelope!=sha256.Sum256(blob) {return zero,fail}
	if len(b.owner)!=ed25519.PublicKeySize||len(b.approval)!=ed25519.PublicKeySize||string(b.owner)==string(b.approval) {return zero,fail}
	message:=intentBytes(i)
	if !ed25519.Verify(b.owner,message,first)||!ed25519.Verify(b.approval,message,second){return zero,fail}
	// Consume atomically before an authorized operation. No automatic replay.
	delete(b.pending,i.Challenge)
	d,e:=openConfig(blob,b.key,b.issuer,b.instance,b.release)
	if e!=nil{return zero,fail}
	b.effects++
	return d,nil
}
func TestKeyApprovalBoundary(t *testing.T) {
	owner,ownerPriv,e:=ed25519.GenerateKey(rand.Reader);if e!=nil{t.Fatal(e)}
	approval,approvalPriv,e:=ed25519.GenerateKey(rand.Reader);if e!=nil{t.Fatal(e)}
	issuer,issuerPriv,e:=ed25519.GenerateKey(rand.Reader);if e!=nil{t.Fatal(e)}
	d:=config(1,1);key:=randomBytes(32)
	blob,e:=seal(d,key,issuerPriv,true);if e!=nil{t.Fatal(e)}
	b:=&broker{key:key,owner:owner,approval:approval,issuer:issuer,instance:d.Instance,release:d.Release,policy:1,now:100,pending:map[string]intent{}}
	sign:=func(i intent)([]byte,[]byte){p:=intentBytes(i);return ed25519.Sign(ownerPriv,p),ed25519.Sign(approvalPriv,p)}
	refuse:=func(label string,i intent,blob,a,c []byte){
		t.Helper()
		before:=b.effects
		if _,e:=b.use(i,blob,a,c);e==nil||b.effects!=before{t.Fatalf("unauthorized effect: %s",label)}
	}
	i:=b.issue(blob);a,c:=sign(i)
	refuse("no approval",i,blob,nil,nil)
	refuse("single signature",i,blob,a,nil)
	refuse("same signer twice",i,blob,a,a)
	refuse("swapped signers",i,blob,c,a)
	altered:=i;altered.Operation="unlock-storage"
	x,y:=sign(altered);refuse("wrong operation",altered,blob,x,y)
	altered=i;altered.Instance="foreign"
	x,y=sign(altered);refuse("wrong instance",altered,blob,x,y)
	changed:=append([]byte(nil),blob...);changed[len(changed)-1]^=1
	refuse("changed envelope",i,changed,a,c)
	t.Log("PASS single/missing/substituted approval, foreign scope and modified envelope refused")
	// At most one successful key operation from concurrent duplicate requests.
	var wg sync.WaitGroup
	results:=make(chan bool,2)
	for j:=0;j<2;j++{
		wg.Add(1)
		go func(){defer wg.Done();actual,e:=b.use(i,blob,a,c);results<-e==nil&&len(actual.Sources)==1&&actual.Sources[0]==d.Sources[0]}()
	}
	wg.Wait();close(results);success:=0
	for ok:=range results{if ok{success++}}
	if success!=1||b.effects!=1{t.Fatal("one-shot key operation not established")}
	refuse("replayed challenge",i,blob,a,c)
	t.Log("PASS exact authorized key operation once under concurrent duplicate; replay refused")
	stale:=b.issue(blob);a,c=sign(stale);b.policy++
	refuse("policy withdrawn",stale,blob,a,c)
	expired:=b.issue(blob);a,c=sign(expired);b.now=expired.Expires
	refuse("expired approval",expired,blob,a,c)
	missing:=b.issue(blob);a,c=sign(missing)
	b.pending=map[string]intent{}
	refuse("missing challenge after restart",missing,blob,a,c)
	t.Log("PASS changed policy, expired approval and absent challenge refused")
	newIntent:=b.issue(blob);a,c=sign(newIntent)
	if _,e:=b.use(newIntent,blob,a,c);e!=nil||b.effects!=2{t.Fatal("fresh reauthorization")}
	t.Log("PASS fresh authorization after policy generation change")
	// Explicit residual: a compromised broker/endpoint with the actual key
	// can decrypt without the approval interface. This is not hardware MFA.
	if _,e:=openConfig(blob,b.key,b.issuer,b.instance,b.release);e!=nil{t.Fatal("key possession control")}
	t.Log("OBSERVED residual: possession of decrypted key bypasses approval API; broker and active endpoint remain TCB")
}
