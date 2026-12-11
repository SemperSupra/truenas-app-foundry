// Public synthetic configuration-volume oracle; not an application broker.
package main

import (
    "encoding/json"
    "errors"
    "fmt"
    "io"
    "os"
    "sort"
    "syscall"
)

const uid = 65532
const marker = "public-volume-fixture\n"
const root = "/config"

type result struct {
    Status string `json:"status"`
    UID int `json:"uid"`
    GID int `json:"gid"`
    Groups []int `json:"groups"`
}

func owned(path string, mode os.FileMode, dir bool) bool {
    info, err := os.Lstat(path)
    if err != nil { return false }
    st, ok := info.Sys().(*syscall.Stat_t)
    if !ok || st.Uid != uid || st.Gid != uid { return false }
    if dir && !info.IsDir() || !dir && !info.Mode().IsRegular() { return false }
    return info.Mode().Perm() == mode && info.Mode() & (os.ModeSetuid|os.ModeSetgid|os.ModeSticky) == 0
}

func check(groups []int) string {
    if os.Getuid() != uid || os.Geteuid() != uid || os.Getgid() != uid || os.Getegid() != uid { return "IDENTITY" }
    has568 := false
    for _, g := range groups {
        if g == 568 { has568 = true } else if g != uid { return "GROUPS" }
    }
    if !has568 { return "GROUPS" }
    if !owned(root,0700,true) { return "DIRECTORY_METADATA" }
    if !owned(root+"/marker.txt",0400,false) { return "FILE_METADATA" }
    f, err := os.Open(root+"/marker.txt")
    if err != nil { return "READ_FAILED" }
    data, err := io.ReadAll(io.LimitReader(f,128))
    f.Close()
    if err != nil || string(data) != marker { return "MARKER_MISMATCH" }
    var stat syscall.Statfs_t
    if syscall.Statfs(root,&stat) != nil { return "MOUNT_UNKNOWN" }
    // Linux ST_RDONLY = 1. Independent host mount inspection is also required.
    if stat.Flags & 1 == 0 { return "MOUNT_WRITABLE" }
    // Only the run-owned synthetic directory and a new exclusive name.
    w, err := os.OpenFile(root+"/.readonly-check",os.O_CREATE|os.O_EXCL|os.O_WRONLY,0600)
    if err == nil {
        w.Close()
        os.Remove(root+"/.readonly-check")
        return "UNEXPECTED_WRITE"
    }
    if !errors.Is(err,syscall.EROFS) { return "WRITE_DENIAL_UNKNOWN" }
    return "PASS"
}

func main() {
    groups, err := os.Getgroups()
    sort.Ints(groups)
    status := "GROUPS"
    if err == nil { status = check(groups) }
    b, err := json.Marshal(result{status,os.Geteuid(),os.Getegid(),groups})
    if err != nil { os.Exit(3) }
    fmt.Println(string(b))
    if status != "PASS" { os.Exit(2) }
}
