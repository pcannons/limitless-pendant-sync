import Foundation

/// An append-only `BatchIngestRequest` file, byte-compatible with what
/// pendant-cli writes, so `pendant decode` reads it unchanged.
///
/// Each message is written and fsynced before `append` returns. The caller
/// acks (deletes) the page on the Pendant only after that, so a crash can
/// never lose audio the Pendant has already freed.
public final class CaptureFile {
    public let url: URL
    public private(set) var messageCount = 0
    public private(set) var byteCount = 0
    public let createdAt: Date
    public private(set) var lastAppendAt: Date

    private let handle: FileHandle

    public init(directory: URL, now: Date = Date()) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyyMMdd-HHmmss-SSS"
        url = directory.appendingPathComponent("\(formatter.string(from: now))-\(UUID().uuidString).bin.partial")
        FileManager.default.createFile(atPath: url.path, contents: nil)
        handle = try FileHandle(forWritingTo: url)
        createdAt = now
        lastAppendAt = now
    }

    public func append(message: Data, now: Date = Date()) throws {
        var record = Data([0x0A])
        record.append(Varint.encode(UInt64(message.count)))
        record.append(message)
        try handle.write(contentsOf: record)
        try handle.synchronize()
        messageCount += 1
        byteCount += record.count
        lastAppendAt = now
    }

    /// Closes the file and renames it to `.bin`. Returns nil (and deletes it) if empty.
    public func finish(bleIdentifier: String) throws -> URL? {
        if messageCount > 0, !bleIdentifier.isEmpty {
            let id = Data(bleIdentifier.utf8)
            var record = Data([0x12])
            record.append(Varint.encode(UInt64(id.count)))
            record.append(id)
            try handle.write(contentsOf: record)
            try handle.synchronize()
        }
        try handle.close()
        guard messageCount > 0 else {
            try? FileManager.default.removeItem(at: url)
            return nil
        }
        let done = url.deletingPathExtension()
        try FileManager.default.moveItem(at: url, to: done)
        return done
    }

    /// Partial files left by a crash are still valid captures (every record
    /// was fsynced); rename them so they get delivered.
    public static func recoverPartials(in directory: URL) -> [URL] {
        let files = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)) ?? []
        return files.filter { $0.pathExtension == "partial" }.compactMap { partial in
            let done = partial.deletingPathExtension()
            let size = (try? partial.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
            if size == 0 {
                try? FileManager.default.removeItem(at: partial)
                return nil
            }
            return (try? FileManager.default.moveItem(at: partial, to: done)) != nil ? done : nil
        }
    }
}

enum Varint {
    static func encode(_ value: UInt64) -> Data {
        var v = value
        var out = Data()
        while v > 0x7F {
            out.append(UInt8(v & 0x7F) | 0x80)
            v >>= 7
        }
        out.append(UInt8(v))
        return out
    }
}
