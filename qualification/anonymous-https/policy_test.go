// Public synthetic reference only: actual server-authenticated TLS, no identity enrollment.
// This is not a storage controller or a production authorization implementation.
package anonymousfixture

import (
	"bytes"
	"crypto/tls"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httptrace"
	"os"
	"sync"
	"testing"
)

type policy struct {
	revision uint64
	read, upload, remove bool
}
type fixture struct {
	mu sync.Mutex
	p policy
	inbox []byte
}
func (f *fixture) set(p policy) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if p.revision <= f.p.revision { return errors.New("stale policy") }
	f.p = p
	return nil
}
func (f *fixture) ServeHTTP(w http.ResponseWriter, q *http.Request) {
	// No identity provider is implemented here. Never silently turn a failed
	// authentication attempt into an anonymous request.
	if q.Header.Get("Authorization") != "" {
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	// Match a finite set of exact resources/operations, not file-system paths.
	if q.URL.RawQuery != "" || q.URL.RawPath != "" || q.URL.Path != q.URL.EscapedPath() {
		w.WriteHeader(http.StatusForbidden)
		return
	}
	// Bound input independently; no filesystem or arbitrary storage effects.
	var data []byte
	if q.Method == http.MethodPut && q.URL.Path == "/v1/scratch/inbox" {
		var err error
		data, err = io.ReadAll(http.MaxBytesReader(w,q.Body,1024))
		if err != nil { w.WriteHeader(http.StatusRequestEntityTooLarge); return }
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	// In this bounded fixture decision and effect share a linearization point.
	// An existing TLS connection is not a grant. Re-evaluate current policy.
	switch {
	case q.Method == http.MethodGet && q.URL.Path == "/v1/publications/public" && f.p.read:
		_, _ = w.Write([]byte("public synthetic payload"))
	case q.Method == http.MethodPut && q.URL.Path == "/v1/scratch/inbox" && f.p.upload:
		if f.inbox != nil { w.WriteHeader(http.StatusConflict); return }
		if len(data)==0 { w.WriteHeader(http.StatusBadRequest); return }
		f.inbox = append([]byte(nil),data...)
		w.WriteHeader(http.StatusCreated)
	case q.Method == http.MethodDelete && q.URL.Path == "/v1/scratch/inbox" && f.p.remove:
		if f.inbox==nil { w.WriteHeader(http.StatusNotFound); return }
		f.inbox=nil
		w.WriteHeader(http.StatusNoContent)
	default:
		w.WriteHeader(http.StatusForbidden)
	}
}
func TestActualAnonymousTLS(t *testing.T) {
	profile:=os.Getenv("FIXTURE_PROFILE")
	if profile!="read-only" && profile!="scratch" { t.Fatal("unknown profile") }
	f:=&fixture{}
	s:=httptest.NewTLSServer(f)
	defer s.Close()
	c:=s.Client()
	defer c.CloseIdleConnections()
	tr:=c.Transport.(*http.Transport)
	if tr.TLSClientConfig.InsecureSkipVerify || tr.TLSClientConfig.RootCAs==nil {t.Fatal("server trust unavailable")}
	var reused bool
	request:=func(method,path string,body []byte,auth string,want int) []byte {
		t.Helper()
		q,err:=http.NewRequest(method,s.URL+path,bytes.NewReader(body));if err!=nil {t.Fatal(err)}
		if auth!="" {q.Header.Set("Authorization",auth)}
		trace:=&httptrace.ClientTrace{GotConn:func(info httptrace.GotConnInfo){reused=info.Reused}}
		q=q.WithContext(httptrace.WithClientTrace(q.Context(),trace))
		resp,err:=c.Do(q);if err!=nil {t.Fatal(err)}
		defer resp.Body.Close()
		b,err:=io.ReadAll(resp.Body);if err!=nil {t.Fatal(err)}
		if resp.StatusCode!=want {t.Fatalf("status %s %s: %d != %d",method,path,resp.StatusCode,want)}
		if resp.TLS==nil || len(resp.TLS.VerifiedChains)==0 || resp.TLS.Version<tls.VersionTLS12 {t.Fatal("TLS not verified")}
		return b
	}
	request("GET","/v1/publications/public",nil,"",403)
	request("PUT","/v1/scratch/inbox",[]byte("x"),"",403)
	t.Log("PASS default anonymous disabled")
	if err:=f.set(policy{revision:1,read:true,upload:profile=="scratch"});err!=nil {t.Fatal(err)}
	if string(request("GET","/v1/publications/public",nil,"",200))!="public synthetic payload" {t.Fatal("public bytes")}
	if !reused {t.Fatal("same TLS transport not reused")}
	request("GET","/v1/publications/private",nil,"",403)
	request("GET","/v1/inventory",nil,"",403)
	request("POST","/v1/storage/unlock",nil,"",403)
	request("POST","/v1/policy",nil,"",403)
	request("GET","/v1/publications/public",nil,"Bearer invalid-synthetic",401)
	request("GET","/v1/publications/public?scope=private",nil,"",403)
	request("GET","/v1/publications/%70rivate",nil,"",403)
	t.Log("PASS anonymous TLS public read, private/control denial and no invalid-auth fallback")
	if profile=="scratch" {
		request("PUT","/v1/scratch/inbox",bytes.Repeat([]byte{1},1025),"",413)
		request("PUT","/v1/scratch/inbox",[]byte("synthetic scratch"),"",201)
		request("PUT","/v1/scratch/inbox",[]byte("overwrite"),"",409)
		request("DELETE","/v1/scratch/inbox",nil,"",403)
		f.mu.Lock();ok:=string(f.inbox)=="synthetic scratch";f.mu.Unlock()
		if !ok {t.Fatal("scratch effect")}
		if err:=f.set(policy{revision:2,read:true,remove:true});err!=nil {t.Fatal(err)}
		request("PUT","/v1/scratch/inbox",[]byte("denied"),"",403)
		request("DELETE","/v1/scratch/inbox",nil,"",204)
		f.mu.Lock();ok=f.inbox==nil;f.mu.Unlock()
		if !ok {t.Fatal("delete effect")}
	} else {
		request("PUT","/v1/scratch/inbox",[]byte("denied"),"",403)
		request("DELETE","/v1/scratch/inbox",nil,"",403)
	}
	t.Log("PASS separately scoped create/overwrite/delete and body bound")
	if err:=f.set(policy{revision:3});err!=nil {t.Fatal(err)}
	if err:=f.set(policy{revision:1,read:true,upload:true,remove:true});err==nil {t.Fatal("stale revision admitted")}
	request("GET","/v1/publications/public",nil,"",403)
	if !reused {t.Fatal("revocation not exercised on reused connection")}
	request("PUT","/v1/scratch/inbox",[]byte("denied"),"",403)
	request("DELETE","/v1/scratch/inbox",nil,"",403)
	f.mu.Lock();empty:=f.inbox==nil;f.mu.Unlock()
	if !empty {t.Fatal("unexpected effect")}
	t.Log("PASS policy withdrawal on existing TLS transport; stale policy refused")
}
