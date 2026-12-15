import Foundation

/// Copies a complete file into the watched folder without exposing a partial audio file.
public enum AudioImport {
  public static let extensions: Set<String> = ["m4a", "mp3", "wav", "flac", "aac", "ogg", "opus", "webm"]

  public enum ImportError: LocalizedError {
    case unsupported, notFile, voiceMemos
    public var errorDescription: String? {
      switch self {
      case .unsupported: "Choose an M4A, MP3, WAV, FLAC, AAC, OGG, OPUS or WebM audio file."
      case .notFile: "The selected audio file is not available."
      case .voiceMemos: "This watcher uses the Voice Memos library, which cannot accept imported files. Configure a normal recordings folder for the watcher first."
      }
    }
  }

  /// Returns the new file. Existing recordings are never replaced, even on a name collision.
  public static func copy(_ source: URL, into directory: URL) throws -> URL {
    let fm = FileManager.default
    guard extensions.contains(source.pathExtension.lowercased()) else { throw ImportError.unsupported }
    guard (try? source.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true else { throw ImportError.notFile }
    guard !fm.fileExists(atPath: directory.appendingPathComponent("CloudRecordings.db").path) else {
      throw ImportError.voiceMemos
    }
    let temporary = directory.appendingPathComponent(".whosaid-import-\(UUID().uuidString).partial")
    defer { try? fm.removeItem(at: temporary) }
    try fm.copyItem(at: source, to: temporary)
    let stem = source.deletingPathExtension().lastPathComponent.trimmingCharacters(in: CharacterSet(charactersIn: "."))
    let safeStem = stem.isEmpty ? "audio" : stem
    let ext = source.pathExtension
    var candidate = directory.appendingPathComponent("\(safeStem).\(ext)")
    while true {
      do {
        try fm.moveItem(at: temporary, to: candidate)
        return candidate
      } catch {
        guard fm.fileExists(atPath: candidate.path) else { throw error }
        candidate = directory.appendingPathComponent("\(safeStem)-\(UUID().uuidString).\(ext)")
      }
    }
  }
}
