// Generic public Foundry lifecycle control. Not a product or identity broker.
package main
import (
 "context"
 "encoding/json"
 "fmt"
 "log"
 "net/http"
 "os"
 "os/signal"
 "strings"
 "syscall"
 "time"
)
var version = "unversioned"
const stateFile = "/state/witness"
func main() {
 if len(os.Args)==2 && os.Args[1]=="health" {
  c:=http.Client{Timeout:2*time.Second}
  r,e:=c.Get("http://127.0.0.1:8080/healthz");if e!=nil{os.Exit(1)};defer r.Body.Close()
  var h struct{Status string `json:"status"`; Version string `json:"version"`}
  if r.StatusCode!=200||json.NewDecoder(r.Body).Decode(&h)!=nil||h.Status!="ready"||h.Version!=version{os.Exit(1)}
  return
 }
 if os.Geteuid()==0 || version=="unversioned" {log.Fatal("ordinary versioned control required")}
 // Read a nonsecret externally retained synthetic witness. Never create or
 // overwrite it at startup: loss of state must be detectable.
 witness,e:=os.ReadFile(stateFile)
 if e!=nil||len(witness)==0||len(witness)>128||strings.ContainsAny(string(witness),"\r\n"){log.Fatal("retained witness required")}
 mux:=http.NewServeMux()
 mux.HandleFunc("/healthz",func(w http.ResponseWriter,r *http.Request){
  if r.Method!="GET"{w.WriteHeader(405);return}
  v,e:=os.ReadFile(stateFile);if e!=nil||string(v)!=string(witness){http.Error(w,"unready",503);return}
  w.Header().Set("Content-Type","application/json")
  _=json.NewEncoder(w).Encode(map[string]any{"status":"ready","version":version,"witness":string(v),"uid":os.Geteuid()})
 })
 mux.HandleFunc("/",func(w http.ResponseWriter,r *http.Request){
  if r.URL.Path!="/"||r.Method!="GET"{http.NotFound(w,r);return}
  w.Header().Set("Content-Type","text/html; charset=utf-8");w.Header().Set("Cache-Control","no-store")
  fmt.Fprintf(w,"<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'><title>Foundry OCI lifecycle control</title><style>body{font:16px/1.6 system-ui,sans-serif;background:#f4f6fa;color:#19283b;margin:0}main{max-width:760px;margin:48px auto;padding:24px}section{border:1px solid #c6d0dd;background:white;border-radius:12px;padding:24px}h1{font-size:clamp(1.7rem,5vw,2.4rem)}.label{color:#48586d}.ok{color:#175b37;font-weight:700}</style><main><p class='label'>PUBLIC SYNTHETIC QUALIFICATION</p><h1>Versioned OCI lifecycle</h1><section><p class='ok'>Service ready</p><h2>Version %s</h2><p>Retained synthetic state is present.</p><p>Runtime: unprivileged, immutable container.</p></section><p>Reference control only — not an application release.</p></main></html>",version)
 })
 srv:=http.Server{Addr:"0.0.0.0:8080",Handler:mux,ReadHeaderTimeout:3*time.Second,ReadTimeout:5*time.Second,WriteTimeout:5*time.Second}
 ctx,stop:=signal.NotifyContext(context.Background(),syscall.SIGTERM,os.Interrupt);defer stop()
 go func(){<-ctx.Done();c,cancel:=context.WithTimeout(context.Background(),4*time.Second);defer cancel();_ =srv.Shutdown(c)}()
 if e:=srv.ListenAndServe();e!=nil&&e!=http.ErrServerClosed{log.Fatal("listener failed")}
}
