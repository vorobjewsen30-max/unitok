package app.stasya.unitok;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.util.Base64;

/** Stable channel protocol, shared with the offline release tool. No executable URL in the feed. */
final class Release {
    static final int CAP = 16 * 1024 * 1024;
    static final String APP = "app.stasya.unitok";
    static final String HEADER = "UNITOK-ANDROID-STABLE-1";
    final int code, size;
    final String version, hash;

    private Release(int code, String version, int size, String hash) throws IOException {
        if (code < 1 || code > 2100000000 || !version.matches("[0-9]{1,6}(\\.[0-9]{1,6}){2}") ||
            size < 1 || size > CAP || !hash.matches("[0-9a-f]{64}")) throw new IOException("Fields");
        this.code = code;
        this.size = size;
        this.version = version;
        this.hash = hash;
    }

    String filename() { return "Unitok-" + version + ".apk"; }

    static Release verify(byte[] bytes, PublicKey key, String origin, String site) throws Exception {
        if (bytes.length > 4096) throw new IOException("Limit");
        String text = new String(bytes, StandardCharsets.US_ASCII);
        String[] parts = text.split("\n", -1);
        if (parts.length != 10 || !parts[9].isEmpty() || !HEADER.equals(parts[0]) ||
            !APP.equals(parts[1]) || !origin.equals(parts[2]) || !site.equals(parts[3]))
            throw new IOException("Channel");
        Signature verifier = Signature.getInstance("SHA256withRSA");
        verifier.initVerify(key);
        verifier.update(bytes, 0, bytes.length - parts[8].length() - 1);
        if (!verifier.verify(Base64.getDecoder().decode(parts[8]))) throw new SignatureException();
        Release r = new Release(Integer.parseInt(parts[4]), parts[5], Integer.parseInt(parts[6]), parts[7]);
        if (!Integer.toString(r.code).equals(parts[4]) || !Integer.toString(r.size).equals(parts[6]))
            throw new IOException("Number format");
        return r;
    }

    boolean isNew(long installed, long lastSeen) { return code > installed && code >= lastSeen; }

    void verifyFile(File apk) throws Exception {
        if (apk.length() != size || !hash.equals(sha256(apk))) throw new IOException("APK integrity");
    }

    static String sha256(File apk) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        try (FileInputStream in = new FileInputStream(apk)) {
            byte[] buf = new byte[16384];
            int n, count = 0;
            while ((n = in.read(buf)) != -1) {
                if ((count += n) > CAP) throw new IOException("APK too large");
                md.update(buf, 0, n);
            }
        }
        StringBuilder out = new StringBuilder();
        for (byte b : md.digest()) out.append(Integer.toHexString((b & 255) | 256).substring(1));
        return out.toString();
    }
}
