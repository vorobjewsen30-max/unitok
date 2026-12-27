package app.stasya.unitok;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.*;
import java.util.Arrays;
import java.util.Base64;

/** Desktop-only. Never compiled into the mobile client. */
public final class SignRelease {
    public static void main(String[] args) throws Exception {
        File apk = new File(args[0]);
        Path out = Paths.get(args[1]);
        String version = args[3];
        int code = Integer.parseInt(args[2]);
        char[] password = System.getenv("UNITOK_KEY_PASS").toCharArray();
        KeyStore store = KeyStore.getInstance("PKCS12");
        try (FileInputStream in = new FileInputStream(System.getenv("UNITOK_KEYSTORE"))) {
            store.load(in, password);
        }
        String alias = System.getenv().getOrDefault("UNITOK_KEY_ALIAS", "unitok");
        java.security.cert.Certificate cert = store.getCertificate(alias);
        StringBuilder thumbprint = new StringBuilder();
        for (byte b : MessageDigest.getInstance("SHA-256").digest(cert.getEncoded()))
            thumbprint.append(String.format("%02x", b & 255));
        if (!args[4].equals(thumbprint.toString())) throw new SecurityException("Different APK signer");
        String payload = String.join("\n", Release.HEADER, Release.APP, Server.ORIGIN, Server.SITE,
            Integer.toString(code), version, Long.toString(apk.length()), Release.sha256(apk)) + "\n";
        Signature sig = Signature.getInstance("SHA256withRSA");
        sig.initSign((PrivateKey)store.getKey(alias, password));
        Arrays.fill(password, '\0');
        sig.update(payload.getBytes(StandardCharsets.US_ASCII));
        byte[] manifest = (payload + Base64.getEncoder().encodeToString(sig.sign()) + "\n")
            .getBytes(StandardCharsets.US_ASCII);
        Release release = Release.verify(manifest, cert.getPublicKey(), Server.ORIGIN, Server.SITE);
        release.verifyFile(apk);
        Files.createDirectories(out);
        Path channel = out.resolve("stable.txt");
        if (Files.exists(channel)) {
            Release last = Release.verify(Files.readAllBytes(channel), cert.getPublicKey(), Server.ORIGIN, Server.SITE);
            if (last.code >= code) throw new IllegalArgumentException("Increase android:versionCode");
        }
        Path asset = out.resolve(release.filename());
        Files.copy(apk.toPath(), asset);
        release.verifyFile(asset.toFile());
        Path tmp = Files.createTempFile(out, ".stable", ".tmp");
        Files.write(tmp, manifest);
        Files.move(tmp, channel, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        System.out.println("Prepared " + asset + " and " + channel);
    }
}
