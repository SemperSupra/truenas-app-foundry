package fixture;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.EnumSet;
import java.util.concurrent.TimeUnit;
import java.net.Socket;
import com.hierynomus.smbj.SMBClient;
import com.hierynomus.smbj.SmbConfig;
import com.hierynomus.smbj.connection.Connection;
import com.hierynomus.smbj.auth.AuthenticationContext;
import com.hierynomus.smbj.session.Session;
import com.hierynomus.smbj.share.DiskShare;
import com.hierynomus.smbj.share.File;
import com.hierynomus.msdtyp.AccessMask;
import com.hierynomus.mserref.NtStatus;
import com.hierynomus.mssmb2.*;
public class MobileProbe {
    static final String HOST="10.0.2.2";
    // MS-ERREF wire NTSTATUS. SMBJ 0.13.0's NtStatus enum omits this
    // value; SMBApiException.getStatusCode() exposes the wire long.
    static final long STATUS_MEDIA_WRITE_PROTECTED=0xC00000A2L;
    static boolean readonlyDenied(long status) {
        return status==NtStatus.STATUS_ACCESS_DENIED.getValue() || status==STATUS_MEDIA_WRITE_PROTECTED;
    }
    static final byte[] CHUNK=new byte[65536];
    static { for(int i=0;i<CHUNK.length;i++) CHUNK[i]=(byte)i; }
    static void require(boolean b){if(!b)throw new IllegalStateException("fixture oracle");}
    static void say(String s){System.out.println("FDY_MOBILE_CLIENT "+s);}
    static File open(DiskShare share,String name,boolean write){
        return share.openFile(name,EnumSet.of(write?AccessMask.GENERIC_WRITE:AccessMask.GENERIC_READ),
            EnumSet.noneOf(com.hierynomus.msfscc.FileAttributes.class),SMB2ShareAccess.ALL,
            write?SMB2CreateDisposition.FILE_OVERWRITE_IF:SMB2CreateDisposition.FILE_OPEN,
            EnumSet.noneOf(SMB2CreateOptions.class));
    }
    static void verify(DiskShare share,byte[] expected) throws Exception {
        MessageDigest d=MessageDigest.getInstance("SHA-256");int total=0;
        try(File f=open(share,"payload.bin",false);InputStream in=f.getInputStream()){
            byte[] buf=new byte[65536];int n;while((n=in.read(buf))!=-1){d.update(buf,0,n);total+=n;}
        }
        require(total==16*1024*1024&&Arrays.equals(d.digest(),expected));
    }
    public static void main(String[] args) throws Exception {
        require(readonlyDenied(0xC0000022L)&&readonlyDenied(0xC00000A2L)&&!readonlyDenied(0)&&!readonlyDenied(0xC000000DL));
        require("Dalvik".equals(System.getProperty("java.vm.name")));
        say("ANDROID_RUNTIME "+android.os.Build.VERSION.SDK_INT);
        MessageDigest d=MessageDigest.getInstance("SHA-256");
        for(int i=0;i<256;i++)d.update(CHUNK);
        byte[] expected=d.digest();
        SmbConfig config=SmbConfig.builder().withDialects(SMB2Dialect.SMB_3_1_1,SMB2Dialect.SMB_3_0_2,SMB2Dialect.SMB_3_0)
            .withSigningRequired(true).withEncryptData(true).withTimeout(20,TimeUnit.SECONDS).build();
        long t=android.os.SystemClock.elapsedRealtimeNanos();
        try(SMBClient client=new SMBClient(config);Connection conn=client.connect(HOST,1445)){
            Session session=conn.authenticate(new AuthenticationContext("nobody","fixture-public-pass".toCharArray(),null));
            try(DiskShare share=(DiskShare)session.connectShare("fixture")){
                require(share.fileExists("marker.txt"));
                try(File f=open(share,"payload.bin",true)){
                    for(int i=0;i<256;i++)require(f.write(CHUNK,(long)i*CHUNK.length)==CHUNK.length);
                    f.flush();
                }
                verify(share,expected);say("PASS encrypted-library-rw");
            }
            try(DiskShare share=(DiskShare)session.connectShare("fixture_ro")){
                verify(share,expected);
                boolean denied=false;
                try(File f=open(share,"denied.txt",true)){f.write(new byte[]{1},0);f.flush();}
                catch(SMBApiException e){long status=e.getStatusCode();denied=readonlyDenied(status);if(!denied)throw e;say("DENIAL_STATUS "+Long.toHexString(status));}
                require(denied&&!share.fileExists("denied.txt"));say("PASS share-readonly-denial");
            }
        }
        say("METRIC total_ns="+(android.os.SystemClock.elapsedRealtimeNanos()-t));
        try(Socket s=new Socket(HOST,18081)){
            s.setSoTimeout(20000);s.getOutputStream().write("DONE\n".getBytes("US-ASCII"));s.shutdownOutput();
            byte[] ack=new byte[3];new java.io.DataInputStream(s.getInputStream()).readFully(ack);
            require(Arrays.equals(ack,"OK\n".getBytes("US-ASCII")));
        }
        say("RESULT PASS");
    }
}
