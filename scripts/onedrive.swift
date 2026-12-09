// État d'envoi et libération d'espace local pour des fichiers OneDrive (File Provider macOS).
//
//   swift scripts/onedrive.swift status <fichier|dossier>...  -> nombre de fichiers envoyés / en attente
//   swift scripts/onedrive.swift evict  <fichier|dossier>...  -> retire la copie locale des fichiers DÉJÀ envoyés
//
// Un fichier non encore envoyé n'est jamais touché. Les fichiers libérés restent visibles
// dans le Finder et sont re-téléchargés à l'ouverture.
import FileProvider
import Foundation

func files(under paths: [String]) -> [URL] {
    var out: [URL] = []
    for p in paths {
        let url = URL(fileURLWithPath: p)
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: p, isDirectory: &isDir) else { continue }
        if !isDir.boolValue { out.append(url); continue }
        let e = FileManager.default.enumerator(at: url, includingPropertiesForKeys: [.isRegularFileKey])
        while let u = e?.nextObject() as? URL {
            if (try? u.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true { out.append(u) }
        }
    }
    return out
}

func state(_ u: URL) -> (uploaded: Bool, local: Bool) {
    let keys: Set<URLResourceKey> = [.ubiquitousItemIsUploadedKey, .ubiquitousItemDownloadingStatusKey]
    let v = try? u.resourceValues(forKeys: keys)
    return (v?.ubiquitousItemIsUploaded ?? false,
            v?.ubiquitousItemDownloadingStatus == .current || v?.ubiquitousItemDownloadingStatus == .downloaded)
}

func evict(_ u: URL) async throws {
    let (identifier, domainID): (NSFileProviderItemIdentifier, NSFileProviderDomainIdentifier) =
        try await withCheckedThrowingContinuation { cont in
            NSFileProviderManager.getIdentifierForUserVisibleFile(at: u) { id, dom, err in
                if let id, let dom { cont.resume(returning: (id, dom)) }
                else { cont.resume(throwing: err ?? CocoaError(.fileNoSuchFile)) }
            }
        }
    let domains = try await NSFileProviderManager.domains()
    guard let domain = domains.first(where: { $0.identifier == domainID }),
          let manager = NSFileProviderManager(for: domain) else { throw CocoaError(.fileNoSuchFile) }
    try await manager.evictItem(identifier: identifier)
}

let args = CommandLine.arguments
guard args.count >= 3, ["status", "evict"].contains(args[1]) else {
    print("usage : onedrive.swift status|evict <chemin>..."); exit(2)
}
let all = files(under: Array(args[2...]))
let pending = all.filter { !state($0).uploaded }
let local = all.filter { state($0).local }
print("\(all.count) fichiers : \(all.count - pending.count) envoyés, \(pending.count) en attente, \(local.count) présents localement")
if args[1] == "status" {
    for u in pending.prefix(10) { print("  en attente : \(u.path)") }
    exit(0)
}
var freed = 0, failed = 0
for u in all where state(u).uploaded && state(u).local {
    do { try await evict(u); freed += 1 } catch { failed += 1; print("  échec : \(u.lastPathComponent) : \(error.localizedDescription)") }
}
print("libérés : \(freed), échecs : \(failed), non envoyés laissés en place : \(pending.count)")
