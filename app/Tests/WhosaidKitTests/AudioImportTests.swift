import Foundation
import Testing
@testable import WhosaidKit

@Test func importCopiesCompleteAudioWithoutOverwriting() throws {
  let root = FileManager.default.temporaryDirectory.appendingPathComponent("whosaid-import-test-\(UUID())")
  let watched = root.appendingPathComponent("watched")
  try FileManager.default.createDirectory(at: watched, withIntermediateDirectories: true)
  defer { try? FileManager.default.removeItem(at: root) }
  let source = root.appendingPathComponent("call.M4A")
  try Data("new audio".utf8).write(to: source)
  let existing = watched.appendingPathComponent(source.lastPathComponent)
  try Data("existing audio".utf8).write(to: existing)
  let imported = try AudioImport.copy(source, into: watched)
  #expect(imported != existing)
  #expect(try Data(contentsOf: existing) == Data("existing audio".utf8))
  #expect(try Data(contentsOf: imported) == Data("new audio".utf8))
  #expect(try Data(contentsOf: source) == Data("new audio".utf8))
  #expect(try FileManager.default.contentsOfDirectory(atPath: watched.path).count == 2)
}

@Test func importRejectsUnsupportedFilesAndVoiceMemosStore() throws {
  let root = FileManager.default.temporaryDirectory.appendingPathComponent("whosaid-import-test-\(UUID())")
  try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
  defer { try? FileManager.default.removeItem(at: root) }
  let text = root.appendingPathComponent("note.txt")
  let audio = root.appendingPathComponent("call.wav")
  try Data().write(to: text)
  try Data().write(to: audio)
  #expect(throws: AudioImport.ImportError.self) { try AudioImport.copy(text, into: root) }
  try Data().write(to: root.appendingPathComponent("CloudRecordings.db"))
  #expect(throws: AudioImport.ImportError.self) { try AudioImport.copy(audio, into: root) }
}
