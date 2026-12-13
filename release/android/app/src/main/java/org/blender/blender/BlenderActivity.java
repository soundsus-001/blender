package org.blender.blender;

import android.content.res.AssetManager;
import android.content.Intent;
import android.net.Uri;
import android.app.Activity;
import android.os.Bundle;
import android.provider.DocumentsContract;
import android.system.Os;
import android.util.Log;
import android.view.View;
import android.view.WindowManager;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

import org.libsdl.app.SDLActivity;

/**
 * Main Blender Activity, extending SDLActivity.
 *
 * Takes care of extracting the Blender portable version runtime directory from the APK assets,
 * in addition to some SDL specific overrides to load the main Blender shared library and an
 * argument helper.
 */
public class BlenderActivity extends SDLActivity {
    private static final String LOG_TAG = "blender";

    @Override
    protected String[] getLibraries() {
        /* Add libblender.so (main Blender executable). */
        return new String[] {
            "SDL3",
            "blender",
        };
    }

    @Override
    protected String[] getArguments() {
        /* Utility hook to pass command-line start-up arguments via ADB.
         *
         * Usage example:
         *   adb shell am start -n org.blender.blender/.BlenderActivity --es args '"--debug-gpu --log ghost.*,gpu.* --log-level debug"'
         *
         * TODO: Disable for non-debug builds, as otherwise this could lead to injection (any other app can launch
         *       the Blender activity with a --python-expr)
         */

        /* NOTE: naively whitespace-split, quoting (as in --python-expr "something space something") is not supported. */
        List<String> arguments = new ArrayList<>();
        Intent intent = getIntent();

        String extraArguments = intent.getStringExtra("args");
        if (extraArguments != null && !extraArguments.trim().isEmpty()) {
            Collections.addAll(arguments, extraArguments.trim().split("\\s+"));
        }

        /* Support opening a .blend file from an Android file browser, copying the file from the opening itent (if any)
           to app-private storage to access the file via a normal path, and add the resulting path to the argument list.*/
        try {
            /* TODO: Handle file intents received while Blender is already running. */
            String blendFile = copyBlendFileFromIntent(intent);
            if (blendFile != null) {
                arguments.add(blendFile);
            }
        }
        catch (IOException e) {
            Log.e(LOG_TAG, "Failed to copy blend file from Android file browser", e);
        }
        return arguments.toArray(new String[0]);
    }

    private String copyBlendFileFromIntent(Intent intent) throws IOException {
        Uri uri = Intent.ACTION_VIEW.equals(intent.getAction()) ? intent.getData() : null;
        if (uri == null) {
            return null;
        }

        File incomingDir = new File(getCacheDir(), "incoming");
        deleteRecursive(incomingDir);
        Files.createDirectories(incomingDir.toPath());

        File destination = Files.createTempFile(incomingDir.toPath(), "blend-", ".blend").toFile();
        try (InputStream source = getContentResolver().openInputStream(uri)) {
            if (source == null) {
                throw new IOException("Failed to open incoming URI: " + uri);
            }
            Files.copy(source, destination.toPath(), StandardCopyOption.REPLACE_EXISTING);
        }

        Log.i(LOG_TAG, "Copied incoming .blend file to " + destination);
        return destination.getAbsolutePath();
    }

    private static void extractAssetDir(AssetManager assets, String path, File targetDir) throws IOException {
        String[] names = assets.list(path);
        if (names == null || names.length == 0) {
            try (InputStream in = assets.open(path)) {
                Files.copy(in, new File(targetDir, path).toPath(), StandardCopyOption.REPLACE_EXISTING);
            }
            return;
        }
        File dir = new File(targetDir, path);
        if (!dir.mkdirs() && !dir.isDirectory()) {
            throw new IOException("Failed to create " + dir);
        }
        for (String name : names) {
            extractAssetDir(assets, path + "/" + name, targetDir);
        }
    }

    private static void deleteRecursive(File file) throws IOException {
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) {
                deleteRecursive(child);
            }
        }
        if (file.exists() && !file.delete()) {
            throw new IOException("Failed to delete " + file);
        }
    }

    /* Ensure the extracted portable version directory is up-to-date and re-extract it if needed. */
    private File extractIfNeeded() throws Exception {
        String extractDirName = "extract";
        String stampFileName = ".extract_stamp";

        File extractDir = new File(getFilesDir(), extractDirName);
        File stampFile = new File(getFilesDir(), stampFileName);

        /* Stamp token: `lastUpdateTime` changes when the app has been updated or re-installed, clean
         * and re-extract in this case. */
        String stampToken = Long.toString(
            getPackageManager().getPackageInfo(getPackageName(), 0).lastUpdateTime);

        if (extractDir.isDirectory()
            && stampFile.isFile()
            && stampToken.equals(new String(Files.readAllBytes(stampFile.toPath()), StandardCharsets.UTF_8))) {
            return extractDir;
        }

        Log.i(LOG_TAG, "Portable version directory missing or outdated, clearing and extracting...");

        /* Fully clean rather than overwrite to ensure files dropped since the previous version do not
         * linger in the extracted tree. */
        deleteRecursive(extractDir);
        extractAssetDir(getAssets(), extractDirName, getFilesDir());

        /* Written last to ensure an interrupted extraction leaves no stamp and re-runs on the next launch. */
        Files.write(stampFile.toPath(), stampToken.getBytes(StandardCharsets.UTF_8));

        Log.i(LOG_TAG, "Portable version directory extracted to " + extractDir);
        return extractDir;
    }

    private void hideNavigationBar() {
        /* Use the same system UI flags as SDL, but keep the status bar visible. */
        View decorView = getWindow().getDecorView();
        int flags = decorView.getSystemUiVisibility();
        flags &= ~(View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
        flags |= View.SYSTEM_UI_FLAG_HIDE_NAVIGATION |
                 View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY |
                 View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION |
                 View.SYSTEM_UI_FLAG_LAYOUT_STABLE;
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        decorView.setSystemUiVisibility(flags);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            hideNavigationBar();
        }
    }

    @Override
    public void onSystemUiVisibilityChange(int visibility) {
        /* Replace SDL's callback, which hides the status bar in fullscreen mode. */
        if (hasWindowFocus()) {
            hideNavigationBar();
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        try {
            File extractDir = extractIfNeeded();

            /* Pass the extractDir path via an environment variable as getFilesDir() isn't directly
             * exposed by the NDK. Also allows defining its paths in less places. Temporary, shall be
             * replaced by a NativeActivity property access, or direct access to the APK assets which
             * would remove the need for extraction altogether. */
            Os.setenv("BLENDER_ANDROID_EXTRACT_DIR", extractDir.getAbsolutePath(), true);

            /* User home and temp directories, emulated from Linux and fed via environment variables.
             * For now, give a custom sub-folder for $HOME, without which the user drops into the app
             * files root (getFilesDir()).
             * TODO: Replace with a proper Blender-side Android implementation. */
            File homeDir = new File(getFilesDir(), "home");
            homeDir.mkdir();
            Os.setenv("HOME", homeDir.getAbsolutePath(), true);
            Os.setenv("TMPDIR", getCacheDir().getAbsolutePath(), true);
        } catch (Exception e) {
            throw new RuntimeException("Failed to extract Blender runtime files", e);
        }

        super.onCreate(savedInstanceState);
    }

    /* ---------------------------------------------------------------------------------------
     * Storage Access Framework bridge.
     *
     * Blender works entirely in POSIX paths: BLI_file, the file browser, the render output path
     * and every importer/exporter open() a string. Android hands back content:// URIs, which those
     * cannot use. So the pickers below copy each picked document into filesDir/incoming/ (or, for
     * saving, hand Blender a scratch path in filesDir/outgoing/ and copy it out afterwards) and the
     * native side only ever sees real paths.
     *
     * Results travel through the filesystem -- filesDir/saf-manifest.txt, one path per line -- so
     * the JNI surface stays at the handful of methods the native side actually calls, and large
     * selections never have to be marshalled as Java arrays.
     *
     * The native side (creator_android_saf.cc) calls safPickOpen/safPickSave, then polls
     * safIsDone/safSaveDone, then reads the manifest or calls safPublish.
     * --------------------------------------------------------------------------------------- */

    private static final int REQ_SAF_OPEN = 0x5AF11;
    private static final int REQ_SAF_SAVE = 0x5AF12;
    private static final String SAF_MANIFEST = "saf-manifest.txt";

    private volatile boolean safImportDone = true;
    private volatile boolean safSaveDone = true;
    private volatile boolean safHasSaveUri = false;
    private Uri safSaveUri = null;

    /** ACTION_OPEN_DOCUMENT, any number of files. Contents are copied into filesDir/incoming/. */
    public void safPickOpen() {
        safImportDone = false;
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        /* Called from Blender's render thread. startActivityForResult must happen on the UI
         * thread or the picker is silently never shown. */
        runOnUiThread(() -> {
            try {
                startActivityForResult(intent, REQ_SAF_OPEN);
            } catch (Exception e) {
                Log.w(LOG_TAG, "no activity can handle ACTION_OPEN_DOCUMENT", e);
                safImportDone = true;
            }
        });
    }

    /** True once the open picker has finished and filesDir/saf-manifest.txt is written. */
    public boolean safIsDone() {
        return safImportDone;
    }

    /** ACTION_CREATE_DOCUMENT. The chosen URI stays here until safPublish spends it. */
    public void safPickSave(String suggestedName) {
        safSaveDone = false;
        safHasSaveUri = false;
        safSaveUri = null;
        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        intent.putExtra(Intent.EXTRA_TITLE, suggestedName);
        /* Same reason as safPickOpen: the caller is the render thread. */
        runOnUiThread(() -> {
            try {
                startActivityForResult(intent, REQ_SAF_SAVE);
            } catch (Exception e) {
                Log.w(LOG_TAG, "no activity can handle ACTION_CREATE_DOCUMENT", e);
                safSaveDone = true;
            }
        });
    }

    public boolean safSaveDone() {
        return safSaveDone;
    }

    public boolean safHasSaveUri() {
        return safHasSaveUri;
    }

    /** Copy a finished file (Blender wrote it in filesDir/outgoing/) to the chosen destination. */
    public boolean safPublish(String path) {
        Uri destination = safSaveUri;
        if (destination == null) {
            Log.w(LOG_TAG, "safPublish with no destination");
            return false;
        }
        File source = new File(path);
        if (!source.isFile()) {
            Log.w(LOG_TAG, "safPublish: not a file: " + path);
            return false;
        }
        try (InputStream in = new java.io.FileInputStream(source);
             java.io.OutputStream out = getContentResolver().openOutputStream(destination, "wt")) {
            if (out == null) {
                Log.w(LOG_TAG, "safPublish: openOutputStream returned null");
                return false;
            }
            byte[] buffer = new byte[256 * 1024];
            int read;
            long total = 0;
            while ((read = in.read(buffer)) > 0) {
                out.write(buffer, 0, read);
                total += read;
            }
            out.flush();
            Log.i(LOG_TAG, "SAF: published " + total + " bytes to " + destination);
            return true;
        } catch (IOException e) {
            Log.w(LOG_TAG, "SAF: safPublish failed", e);
            return false;
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_SAF_OPEN) {
            try {
                writeSafManifest(resultCode == Activity.RESULT_OK ? data : null);
            } catch (Throwable t) {
                Log.w(LOG_TAG, "SAF: import failed", t);
            } finally {
                safImportDone = true;
            }
        } else if (requestCode == REQ_SAF_SAVE) {
            try {
                if (resultCode == Activity.RESULT_OK && data != null && data.getData() != null) {
                    safSaveUri = data.getData();
                    try {
                        getContentResolver().takePersistableUriPermission(
                                safSaveUri, Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                    } catch (SecurityException ignored) {
                        /* One-shot grant is enough for the immediate publish. */
                    }
                    safHasSaveUri = true;
                    Log.i(LOG_TAG, "SAF: save destination " + safSaveUri);
                } else {
                    Log.i(LOG_TAG, "SAF: save cancelled");
                }
            } finally {
                safSaveDone = true;
            }
        }
    }

    /**
     * Copy whatever the open picker returned into filesDir/incoming and record the real paths.
     *
     * Blender is given real files rather than URIs because every importer and every file browser
     * action takes a POSIX path. Two documents with the same name from different folders both get
     * copied -- a numeric suffix keeps them apart instead of silently dropping one.
     */
    private void writeSafManifest(Intent data) throws IOException {
        File manifest = new File(getFilesDir(), SAF_MANIFEST);
        if (data == null) {
            try (java.io.FileOutputStream out = new java.io.FileOutputStream(manifest, false)) {
                /* Empty, so a cancelled pick cannot re-import the previous selection. */
            }
            Log.i(LOG_TAG, "SAF: import cancelled; manifest cleared");
            return;
        }

        ArrayList<Uri> uris = new ArrayList<>();
        android.content.ClipData clip = data.getClipData();
        if (clip != null) {
            for (int i = 0; i < clip.getItemCount(); i++) {
                Uri uri = clip.getItemAt(i).getUri();
                if (uri != null) {
                    uris.add(uri);
                }
            }
        } else if (data.getData() != null) {
            uris.add(data.getData());
        }

        File dir = new File(getFilesDir(), "incoming");
        if (!dir.isDirectory() && !dir.mkdirs()) {
            Log.w(LOG_TAG, "SAF: could not create " + dir);
            return;
        }

        StringBuilder lines = new StringBuilder();
        for (Uri uri : uris) {
            try {
                getContentResolver().takePersistableUriPermission(
                        uri, Intent.FLAG_GRANT_READ_URI_PERMISSION);
            } catch (SecurityException ignored) {
                /* The copy below happens while the one-shot grant is live. */
            }
            File target = uniqueTarget(dir, safDisplayName(uri));
            try (InputStream in = getContentResolver().openInputStream(uri);
                 java.io.OutputStream out = new java.io.FileOutputStream(target)) {
                if (in == null) {
                    Log.w(LOG_TAG, "SAF: openInputStream returned null for " + uri);
                    continue;
                }
                byte[] buffer = new byte[256 * 1024];
                int read;
                while ((read = in.read(buffer)) > 0) {
                    out.write(buffer, 0, read);
                }
            } catch (IOException e) {
                Log.w(LOG_TAG, "SAF: could not copy " + uri, e);
                continue;
            }
            lines.append(target.getAbsolutePath()).append('\n');
            Log.i(LOG_TAG, "SAF: imported " + uri + " -> " + target);
        }
        try (java.io.FileOutputStream out = new java.io.FileOutputStream(manifest, false)) {
            out.write(lines.toString().getBytes(StandardCharsets.UTF_8));
        }
        Log.i(LOG_TAG, "SAF: manifest written, " + uris.size() + " candidate(s)");
    }

    private static File uniqueTarget(File dir, String name) {
        File target = new File(dir, name);
        if (!target.exists()) {
            return target;
        }
        int dot = name.lastIndexOf('.');
        String stem = dot > 0 ? name.substring(0, dot) : name;
        String suffix = dot > 0 ? name.substring(dot) : "";
        for (int n = 2; ; n++) {
            target = new File(dir, stem + " (" + n + ")" + suffix);
            if (!target.exists()) {
                return target;
            }
        }
    }

    private String safDisplayName(Uri uri) {
        String name = null;
        try {
            name = DocumentsContract.getDocumentId(uri);
            int slash = name.lastIndexOf('/');
            if (slash >= 0) {
                name = name.substring(slash + 1);
            }
            int colon = name.indexOf(':');
            if (colon >= 0) {
                name = name.substring(colon + 1);
            }
        } catch (Throwable ignored) {
            /* Not a document URI; fall through to the path segment. */
        }
        if (name == null || name.isEmpty()) {
            name = uri.getLastPathSegment();
        }
        if (name == null || name.isEmpty()) {
            name = "imported";
        }
        return name.replace('/', '_');
    }
}
