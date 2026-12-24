fn main() {
    // the app's own commands need a capability, like every plugin command: without this list they would be allowed
    // for every window. capabilities/default.json: the local start page; pick_path: granted at run time to exactly
    // the engine's origin (main.rs, grant_engine_page)
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(&["engine_status", "restart_engine", "pick_path"])),
    )
    .expect("failed to run the Tauri build script");
}
