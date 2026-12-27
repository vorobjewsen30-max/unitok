package app.stasya.unitok;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.*;
import java.security.cert.CertificateFactory;
import java.util.Arrays;

public final class ReleaseTest {
    interface Checked { void run() throws Exception; }
    static void denied(Checked test) throws Exception {
        try { test.run(); }
        catch (Exception expected) { return; }
        throw new AssertionError("Invalid input accepted");
    }
    public static void main(String[] args) throws Exception {
        Path dir = Paths.get(args[0]);
        String origin = args[2], site = args[3];
        PublicKey key;
        try (InputStream input = Files.newInputStream(Paths.get(args[1]))) {
            key = CertificateFactory.getInstance("X.509").generateCertificate(input).getPublicKey();
        }
        byte[] manifest = Files.readAllBytes(dir.resolve("stable.txt"));
        Release r = Release.verify(manifest, key, origin, site);
        File file = dir.resolve(r.filename()).toFile();
        r.verifyFile(file);
        if (!r.isNew(r.code-1, r.code) || r.isNew(r.code, r.code) ||
            r.isNew(r.code+1, 0) || r.isNew(0, r.code+1)) throw new AssertionError("Version");
        denied(() -> Release.verify(manifest, key, origin, "mismatched-id"));
        denied(() -> Release.verify(manifest, key, "https://example.org", site));
        KeyPairGenerator generator = KeyPairGenerator.getInstance("RSA");
        generator.initialize(2048);
        PublicKey other = generator.generateKeyPair().getPublic();
        denied(() -> Release.verify(manifest, other, origin, site));
        byte[] edited = new String(manifest, StandardCharsets.US_ASCII)
            .replace(r.hash, (r.hash.startsWith("c") ? "d" : "c") + r.hash.substring(1))
            .getBytes(StandardCharsets.US_ASCII);
        denied(() -> Release.verify(edited, key, origin, site));
        byte[] forged = manifest.clone();
        int sig = new String(manifest, StandardCharsets.US_ASCII).indexOf(r.hash) + 65;
        forged[sig] = (byte)(forged[sig] == 'A' ? 'B' : 'A');
        denied(() -> Release.verify(forged, key, origin, site));
        denied(() -> Release.verify(Arrays.copyOf(manifest, manifest.length-2), key, origin, site));
        denied(() -> Release.verify(Arrays.copyOf(manifest, 4097), key, origin, site));
        Path tmp = Files.createTempFile("unitok-integrity-test", ".apk");
        try {
            byte[] binary = Files.readAllBytes(file.toPath());
            binary[19] ^= 1;
            Files.write(tmp, binary);
            denied(() -> r.verifyFile(tmp.toFile()));
            Files.write(tmp, Arrays.copyOf(binary, binary.length - 1));
            denied(() -> r.verifyFile(tmp.toFile()));
        } finally { Files.deleteIfExists(tmp); }
        System.out.println("OK — signed feed, APK, wrong signer, tampering, binding, sizes and version rules");
    }
}
