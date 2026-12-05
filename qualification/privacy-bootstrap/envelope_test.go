// Public synthetic reference: authenticated confidential configuration with
// independently held keys and revision witness. Not product crypto or deniability.
package privacyfixture

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"testing"
)

const format = "FDY1"
const padSize = 4096
type source struct {
	Slot string
	Device string
	Container string
}
type descriptor struct {
	Instance string
	Release string
	Revision uint64
	Sources []source
}
func randomBytes(n int) []byte {
	p := make([]byte,n)
	if _,err:=rand.Read(p);err!=nil {panic("fixture randomness")}
	return p
}
func validate(d descriptor) error {
	if d.Instance=="" || d.Release=="" || d.Revision==0 || len(d.Sources)>32 {return errors.New("descriptor bounds")}
	slots:=map[string]bool{}
	devices:=map[string]bool{}
	for _,s:=range d.Sources {
		if s.Slot=="" || s.Device=="" || s.Container=="" || slots[s.Slot] || devices[s.Device] {return errors.New("ambiguous binding")}
		slots[s.Slot]=true;devices[s.Device]=true
	}
	return nil
}
func aead(key []byte) (cipher.AEAD,error) {
	if len(key)!=32 {return nil,errors.New("key unavailable")}
	b,e:=aes.NewCipher(key);if e!=nil{return nil,e}
	return cipher.NewGCM(b)
}
func signBody(body []byte) []byte {
	return append([]byte("public-fixture/config-signature/v1\x00"),body...)
}
func seal(d descriptor,key []byte,signer ed25519.PrivateKey,padded bool) ([]byte,error) {
	if e:=validate(d);e!=nil{return nil,e}
	body,e:=json.Marshal(d);if e!=nil{return nil,e}
	need:=4+len(body)+ed25519.SignatureSize
	if need>padSize {return nil,errors.New("envelope capacity")}
	size:=need;if padded {size=padSize}
	plain:=make([]byte,size)
	binary.BigEndian.PutUint32(plain[:4],uint32(len(body)))
	copy(plain[4:],body);copy(plain[4+len(body):],ed25519.Sign(signer,signBody(body)))
	g,e:=aead(key);if e!=nil{return nil,e}
	nonce:=randomBytes(g.NonceSize())
	result:=append([]byte(format),nonce...)
	return g.Seal(result,nonce,plain,[]byte(format)),nil
}
func openConfig(blob,key []byte,signer ed25519.PublicKey,instance,release string) (descriptor,error) {
	var zero descriptor
	g,e:=aead(key);if e!=nil{return zero,e}
	min:=4+g.NonceSize()+g.Overhead()+4+ed25519.SignatureSize
	if len(blob)<min || len(blob)>4+g.NonceSize()+g.Overhead()+padSize || string(blob[:4])!=format {return zero,errors.New("envelope refused")}
	plain,e:=g.Open(nil,blob[4:4+g.NonceSize()],blob[4+g.NonceSize():],[]byte(format))
	if e!=nil || len(plain)<4+ed25519.SignatureSize {return zero,errors.New("envelope refused")}
	n:=int(binary.BigEndian.Uint32(plain[:4]));if n<1 || n>len(plain)-4-ed25519.SignatureSize {return zero,errors.New("envelope refused")}
	body:=plain[4:4+n];sig:=plain[4+n:4+n+ed25519.SignatureSize]
	if !ed25519.Verify(signer,signBody(body),sig) {return zero,errors.New("authority refused")}
	var d descriptor
	if e=json.Unmarshal(body,&d);e!=nil {return zero,errors.New("descriptor refused")}
	canonical,e:=json.Marshal(d);if e!=nil || !bytes.Equal(canonical,body) {return zero,errors.New("noncanonical descriptor")}
	if e=validate(d);e!=nil || d.Instance!=instance || d.Release!=release {return zero,errors.New("binding refused")}
	return d,nil
}
// The caller's independently protected witness is essential. A local
// snapshot of both config and witness is NOT independent rollback resistance.
type witness struct {
	known bool
	revision uint64
	digest [32]byte
}
func (w *witness) admit(d descriptor) (string,error) {
	if w==nil || !w.known {return "",errors.New("independent witness unavailable")}
	b,e:=json.Marshal(d);if e!=nil{return "",e}
	h:=sha256.Sum256(b)
	if d.Revision==w.revision && h==w.digest {return "NOOP",nil}
	if d.Revision!=w.revision+1 {return "",errors.New("stale, skipped or conflicting revision")}
	w.revision=d.Revision;w.digest=h
	return "APPLY_REFERENCE",nil
}
func config(n int,rev uint64) descriptor {
	d:=descriptor{Instance:"fixture-instance-private-marker",Release:"fixture-release-private-marker",Revision:rev}
	for i:=0;i<n;i++{
		d.Sources=append(d.Sources,source{fmt.Sprintf("fixture-slot-%d",i),fmt.Sprintf("fixture-device-private-marker-%d",i),fmt.Sprintf("/fixture/private-marker/%d/container",i)})
	}
	return d
}
func TestConfidentialDescriptor(t *testing.T) {
	pub,priv,e:=ed25519.GenerateKey(rand.Reader);if e!=nil {t.Fatal(e)}
	key:=randomBytes(32)
	short,long:=config(1,1),config(8,1)
	raw1,_:=json.Marshal(short);raw8,_:=json.Marshal(long)
	if len(raw1)>=len(raw8)||!bytes.Contains(raw1,[]byte("private-marker")) {t.Fatal("cleartext control")}
	var1,e:=seal(short,key,priv,false);if e!=nil {t.Fatal(e)}
	var8,e:=seal(long,key,priv,false);if e!=nil {t.Fatal(e)}
	if len(var1)>=len(var8){t.Fatal("variable-length contrast")}
	pad1,e:=seal(short,key,priv,true);if e!=nil {t.Fatal(e)}
	pad8,e:=seal(long,key,priv,true);if e!=nil {t.Fatal(e)}
	pad1again,e:=seal(short,key,priv,true);if e!=nil {t.Fatal(e)}
	if len(pad1)!=len(pad8)||len(pad1)!=len(pad1again)||bytes.Equal(pad1,pad1again){t.Fatal("padding or fresh nonce")}
	for _,b:=range [][]byte{var1,var8,pad1,pad8,pad1again}{
		if bytes.Contains(b,[]byte("private-marker")) {t.Fatal("cleartext marker exposed")}
	}
	t.Logf("OBSERVED lengths cleartext=%d/%d variable=%d/%d padded=%d/%d",len(raw1),len(raw8),len(var1),len(var8),len(pad1),len(pad8))
	t.Log("PASS cleartext and length leakage contrast, fresh randomized ciphertext")
	d,e:=openConfig(pad1,key,pub,short.Instance,short.Release)
	if e!=nil || len(d.Sources)!=1 || d.Sources[0]!=short.Sources[0]{t.Fatal("exact positive")}
	for _,test:=range []struct{name string;blob,key []byte;pub ed25519.PublicKey;instance,release string}{
		{"missing-key",pad1,nil,pub,short.Instance,short.Release},
		{"wrong-key",pad1,randomBytes(32),pub,short.Instance,short.Release},
		{"wrong-instance",pad1,key,pub,"foreign",short.Release},
		{"wrong-release",pad1,key,pub,short.Instance,"foreign"},
		{"truncated",pad1[:20],key,pub,short.Instance,short.Release},
	}{
		if _,e:=openConfig(test.blob,test.key,test.pub,test.instance,test.release);e==nil{t.Fatalf("admitted %s",test.name)}
	}
	tampered:=append([]byte(nil),pad1...);tampered[len(tampered)-1]^=1
	if _,e:=openConfig(tampered,key,pub,short.Instance,short.Release);e==nil{t.Fatal("tamper admitted")}
	_,badPriv,_:=ed25519.GenerateKey(rand.Reader)
	bad,e:=seal(short,key,badPriv,true);if e!=nil{t.Fatal(e)}
	if _,e:=openConfig(bad,key,pub,short.Instance,short.Release);e==nil{t.Fatal("forged authority admitted")}
	duplicate:=config(2,1);duplicate.Sources[1].Device=duplicate.Sources[0].Device
	if _,e:=seal(duplicate,key,priv,true);e==nil{t.Fatal("duplicate binding admitted")}
	t.Log("PASS missing/wrong key, ciphertext tamper, wrong authority, instance/release, truncation and duplicate refused")
	w:=&witness{known:true}
	if s,e:=w.admit(d);e!=nil||s!="APPLY_REFERENCE"{t.Fatal("initial")}
	if s,e:=w.admit(d);e!=nil||s!="NOOP"{t.Fatal("repeat")}
	next:=config(2,2)
	nextBlob,e:=seal(next,key,priv,true);if e!=nil{t.Fatal(e)}
	d2,e:=openConfig(nextBlob,key,pub,short.Instance,short.Release);if e!=nil{t.Fatal(e)}
	if s,e:=w.admit(d2);e!=nil||s!="APPLY_REFERENCE"{t.Fatal("update")}
	if _,e:=w.admit(d);e==nil{t.Fatal("rollback admitted")}
	if _,e:=w.admit(config(3,2));e==nil{t.Fatal("same revision conflict")}
	if _,e:=w.admit(config(1,4));e==nil{t.Fatal("skipped revision")}
	var absent *witness
	if _,e:=absent.admit(d2);e==nil{t.Fatal("missing witness")}
	t.Log("PASS independent witness, idempotent no-op, revision update, stale/conflicting/skipped/missing refusal")
	// Deliberate adverse control: restore the witness along with old config.
	// An internally consistent rolled-back state cannot establish freshness.
	restored:=&witness{known:true}
	if s,e:=restored.admit(d);e!=nil||s!="APPLY_REFERENCE"{t.Fatal("rollback negative control not reproduced")}
	t.Log("OBSERVED residual: rollback of config AND independent witness defeats this local reference")
}
