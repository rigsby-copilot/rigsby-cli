// rigsby-stt: on-device speech-to-text with Apple's SpeechAnalyzer (macOS 26+).
//
// Built automatically by rigsby (rigsby_client/voice/apple.py) with:
//   swiftc -O -swift-version 5 -parse-as-library apple_stt.swift -o rigsby-stt
//
// Protocol (--serve): one JSON object per line.
//   startup  -> {"ready": true, "locale": "en_US"}   or {"error": "..."}
//   request  <- {"path": "/path/to/audio.wav"}
//   response -> {"text": "..."}                       or {"error": "..."}
// Audio never leaves the Mac; the model is managed by macOS.

import AVFoundation
import Foundation
import Speech

struct Failure: Error, CustomStringConvertible { let description: String }

func emit(_ object: [String: Any]) {
    let data = (try? JSONSerialization.data(withJSONObject: object)) ?? Data("{\"error\":\"encoding\"}".utf8)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
}

final class Recognizer {
    let locale: Locale

    init(locale: Locale) { self.locale = locale }

    static func make(localeID: String) async throws -> Recognizer {
        guard SpeechTranscriber.isAvailable else {
            throw Failure(description: "Apple speech recognition is not available on this Mac")
        }
        guard let locale = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: localeID)) else {
            throw Failure(description: "Apple speech recognition does not support \(localeID)")
        }
        let recognizer = Recognizer(locale: locale)
        try await recognizer.ensureAssets()
        return recognizer
    }

    func module() -> SpeechTranscriber {
        SpeechTranscriber(locale: locale, preset: .transcription)
    }

    func ensureAssets() async throws {
        let modules: [any SpeechModule] = [module()]
        if await AssetInventory.status(forModules: modules) == .installed { return }
        if let request = try await AssetInventory.assetInstallationRequest(supporting: modules) {
            // Often a no-op even when status isn't .installed; only mention real downloads.
            let started = Date()
            try await request.downloadAndInstall()
            if Date().timeIntervalSince(started) > 2 {
                FileHandle.standardError.write(Data("Downloaded Apple's speech model.\n".utf8))
            }
        }
    }

    func transcribe(path: String) async throws -> String {
        let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
        let transcriber = module()
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        let collect = Task { () -> String in
            var text = ""
            for try await result in transcriber.results { text += String(result.text.characters) }
            return text
        }
        if let end = try await analyzer.analyzeSequence(from: file) {
            try await analyzer.finalizeAndFinish(through: end)
        } else {
            await analyzer.cancelAndFinishNow()
        }
        return try await collect.value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// The first transcription in a process is slow (~3s); do it once at startup.
    func warmUp() async {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("rigsby-stt-warmup-\(getpid()).wav")
        defer { try? FileManager.default.removeItem(at: url) }
        // The buffer must match the file's processing format (float32, non-interleaved),
        // or AVAudioFile raises an Objective-C exception and the process traps.
        guard let format = AVAudioFormat(standardFormatWithSampleRate: 16_000, channels: 1),
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 8_000),
              let samples = buffer.floatChannelData else { return }
        buffer.frameLength = 8_000  // half a second of silence
        samples[0].update(repeating: 0, count: 8_000)
        do {
            let file = try AVAudioFile(forWriting: url, settings: format.settings)
            try file.write(from: buffer)
        } catch { return }  // file closes when it goes out of scope
        _ = try? await transcribe(path: url.path)
    }
}

@main
struct RigsbySTT {
    static func main() async {
        var args = Array(CommandLine.arguments.dropFirst())
        var localeID = "en-US"
        if let i = args.firstIndex(of: "--locale"), i + 1 < args.count {
            localeID = args[i + 1]
            args.removeSubrange(i...(i + 1))
        }

        let recognizer: Recognizer
        do {
            recognizer = try await Recognizer.make(localeID: localeID)
        } catch {
            emit(["error": "\(error)"])
            exit(2)
        }

        if args.first == "--serve" {
            await recognizer.warmUp()
            emit(["ready": true, "locale": recognizer.locale.identifier])
            while let line = readLine() {
                guard let data = line.data(using: .utf8),
                      let request = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let path = request["path"] as? String else {
                    emit(["error": "expected {\"path\": ...}"])
                    continue
                }
                do { emit(["text": try await recognizer.transcribe(path: path)]) } catch { emit(["error": "\(error)"]) }
            }
            return
        }

        guard let path = args.first else {
            FileHandle.standardError.write(Data("usage: rigsby-stt [--locale en-US] (--serve | <audio-file>)\n".utf8))
            exit(64)
        }
        do { print(try await recognizer.transcribe(path: path)) } catch { emit(["error": "\(error)"]); exit(1) }
    }
}
