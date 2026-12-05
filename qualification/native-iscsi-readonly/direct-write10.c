/* Synthetic-only single WRITE(10) to an exact owned disposable native LUN. */
#include <iscsi/iscsi.h>
#include <iscsi/scsi-lowlevel.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>

static int digits(const char *s) {
    if (!s || !*s) return 0;
    for (; *s; ++s) if (!isdigit((unsigned char)*s)) return 0;
    return 1;
}
static int suffix(const char *s, const char *tail) {
    size_t n=strlen(s), t=strlen(tail);
    return n>=t && !strcmp(s+n-t,tail);
}
int main(int argc, char **argv) {
    const char *actions=getenv("GITHUB_ACTIONS"),*repo=getenv("GITHUB_REPOSITORY"),*run=getenv("GITHUB_RUN_ID");
    if (argc!=5 || !actions || strcmp(actions,"true") || !repo ||
        strcmp(repo,"SemperSupra/truenas-app-foundry") || !digits(run) ||
        strlen(run)>30) return 90;
    int ro=!strcmp(argv[4],"ro");
    if (!ro && strcmp(argv[4],"rw")) return 90;
    const char *portal=argv[1],*target=argv[2],*initiator=argv[3];
    if (strncmp(portal,"127.0.0.1:",10) || !digits(portal+10) ||
        strlen(portal+10)>5 || atoi(portal+10)<1025 || atoi(portal+10)>65535 ||
        strncmp(target,"iqn.",4) || strlen(target)>223) return 90;
    for (const char *p=target; *p; ++p)
        if (!(isalnum((unsigned char)*p)||*p=='.'||*p=='-'||*p==':')) return 90;
    char expected_iqn[96],tail[64];
    snprintf(expected_iqn,sizeof expected_iqn,"iqn.2026-12.example.invalid:fdy%s",run);
    snprintf(tail,sizeof tail,":fdy%sdata%s",run,ro?"a":"b");
    if (strcmp(initiator,expected_iqn)||!suffix(target,tail)) return 90;

    struct iscsi_context *ctx=iscsi_create_context(initiator);
    if (!ctx) return 91;
    int connected=0, attempt=0, task_present=0, cdb_ok=0, status=-1, key=-1, ascq=-1, retired=0;
    int sense_len=-1, sense_format=-1, raw_key=-1, raw_ascq=-1, raw_valid=0, raw_match=0;
    struct scsi_task *task=NULL;
    iscsi_set_noautoreconnect(ctx,1);
    iscsi_set_reconnect_max_retries(ctx,0);
    if (iscsi_set_timeout(ctx,20) ||
        iscsi_set_targetname(ctx,target) ||
        iscsi_set_session_type(ctx,ISCSI_SESSION_NORMAL) ||
        iscsi_full_connect_sync(ctx,portal,0)) goto cleanup;
    connected=1;
    unsigned char data[512];memset(data,0x5a,sizeof data);
    attempt=1;
    /* Exactly one bounded, known synthetic sector. No mode-sense precheck,
       no block device path, no other CDB, no fallback, no write replay. */
    task=iscsi_write10_sync(ctx,0,0,data,sizeof data,512,0,0,0,0,0);
    if (!task) goto cleanup;
    task_present=1;
    cdb_ok=(task->cdb_size==10 && task->cdb[0]==0x2a &&
        task->cdb[2]==0 && task->cdb[3]==0 && task->cdb[4]==0 && task->cdb[5]==0 &&
        task->cdb[7]==0 && task->cdb[8]==1 && task->expxferlen==512);
    status=task->status;
    if (status==SCSI_STATUS_CHECK_CONDITION) {
        key=task->sense.key;
        ascq=task->sense.ascq;
        /* libiscsi 1.19.0 CHECK CONDITION retains the response data
           segment with a two-byte sense-length prefix. Decode independently
           and only emit bounded fields, never the payload or raw trace. */
        const unsigned char *p=task->datain.data;
        int n=task->datain.size;
        if (p && n>=2) {
            sense_len=((int)p[0]<<8)|p[1];
            if (sense_len>=1 && sense_len<=n-2) {
                p+=2;
                sense_format=p[0]&0x7f;
                if ((sense_format==0x70 || sense_format==0x71) &&
                    sense_len>=14 && p[7]>=6) {
                    raw_key=p[2]&0xf;
                    raw_ascq=((int)p[12]<<8)|p[13];
                    raw_valid=1;
                } else if ((sense_format==0x72 || sense_format==0x73) && sense_len>=8) {
                    raw_key=p[1]&0xf;
                    raw_ascq=((int)p[2]<<8)|p[3];
                    raw_valid=1;
                }
                raw_match=raw_valid && raw_key==key && raw_ascq==ascq;
            }
        }
    }
cleanup:
    if (task) scsi_free_scsi_task(task);
    if (connected) retired=iscsi_logout_sync(ctx)==0;
    if (iscsi_destroy_context(ctx)!=0) retired=0;
    printf("{\"connected\":%s,\"write_dispatches\":%d,\"task_present\":%s,\"exact_write10_cdb\":%s,\"status\":%d,\"sense_key\":%d,\"ascq\":%d,\"sense_length\":%d,\"sense_format\":%d,\"raw_sense_key\":%d,\"raw_ascq\":%d,\"raw_sense_valid\":%s,\"raw_sense_matches_library\":%s,\"logout\":%s}\n",
        connected?"true":"false",attempt,task_present?"true":"false",cdb_ok?"true":"false",
        status,key,ascq,sense_len,sense_format,raw_key,raw_ascq,raw_valid?"true":"false",raw_match?"true":"false",retired?"true":"false");
    /* Process status describes complete observation, not policy acceptance.
       The Python oracle retains the original strict ASC=27 requirement. */
    return connected&&attempt==1&&task_present&&cdb_ok&&retired?0:92;
}
