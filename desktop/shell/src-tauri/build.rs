fn main() {
    // the app's own commands need a capability (capabilities/default.json), like every plugin command: without this
    // list they would be allowed for every window
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(&["engine_status", "restart_engine"])),
    )
    .expect("failed to run the Tauri build script");
}
