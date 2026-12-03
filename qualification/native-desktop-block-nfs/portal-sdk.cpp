// Generic public Windows SDK probe, only the sole owned loopback fixture.
#include <windows.h>
#include <iscsierr.h>
#include <iscsidsc.h>
#include <cstring>
#include <cstdio>
#include <cwchar>
#pragma comment(lib, "iscsidsc.lib")
static bool env_eq(const wchar_t* name,const wchar_t* value) {
    wchar_t v[128]={};
    DWORD n=GetEnvironmentVariableW(name,v,128);
    return n>0 && n<128 && wcscmp(v,value)==0;
}
int main() {
    if(!env_eq(L"GITHUB_ACTIONS",L"true") ||
       !env_eq(L"GITHUB_REPOSITORY",L"SemperSupra/truenas-app-foundry") ||
       !env_eq(L"RUNNER_ENVIRONMENT",L"github-hosted")) return 2;
    ISCSI_TARGET_PORTAL_INFOW entries[2]={};
    ULONG count=2;
    auto status=ReportIScsiSendTargetPortalsW(&count,entries);
    std::printf("{\"before_status\":%lu,\"before_count\":%lu",
        static_cast<unsigned long>(status),static_cast<unsigned long>(count));
    if(status!=ERROR_SUCCESS || count!=1) {std::puts("}");return 3;}
    auto& e=entries[0];
    const bool exact=wcsncmp(e.Address,L"127.0.0.1",10)==0 && e.Socket==13260;
    const bool any=e.InitiatorName[0]==L'\0' && e.InitiatorPortNumber==0xffffffffUL;
    std::printf(",\"exact_portal\":%s,\"any_initiator\":%s",exact?"true":"false",any?"true":"false");
    if(!exact || !any) {std::puts("}");return 4;}
    ISCSI_TARGET_PORTALW portal={};
    // Copy SDK-defined arrays, not a guessed ABI. No private identity output.
    static_assert(sizeof(portal.Address)==sizeof(e.Address));
    static_assert(sizeof(portal.SymbolicName)==sizeof(e.SymbolicName));
    memcpy(portal.Address,e.Address,sizeof(portal.Address));
    memcpy(portal.SymbolicName,e.SymbolicName,sizeof(portal.SymbolicName));
    portal.Socket=e.Socket;
    const auto rc=RemoveIScsiSendTargetPortalW(nullptr,e.InitiatorPortNumber,&portal);
    std::printf(",\"remove_status\":%lu",static_cast<unsigned long>(rc));
    ISCSI_TARGET_PORTAL_INFOW after[2]={};
    count=2;
    status=ReportIScsiSendTargetPortalsW(&count,after);
    std::printf(",\"after_status\":%lu,\"after_count\":%lu}\n",
       static_cast<unsigned long>(status),static_cast<unsigned long>(count));
    return rc==ERROR_SUCCESS && status==ERROR_SUCCESS && count==0 ? 0:5;
}
