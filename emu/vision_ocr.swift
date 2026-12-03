// OCR скриншота встроенным в macOS Vision: строки текста с рамками в пикселях снимка.
// Сборка: swiftc -O vision_ocr.swift -o vision_ocr
// Запуск: vision_ocr <png> [<png> ...]  -> JSON Lines {"file","w","h","ms","lines":[{"text","conf","x","y","w","h"}]}
import Foundation
import Vision
import AppKit

for path in CommandLine.arguments.dropFirst() {
    guard let img = NSImage(contentsOfFile: path),
          let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        FileHandle.standardError.write("не открыть: \(path)\n".data(using: .utf8)!)
        continue
    }
    let W = Double(cg.width), H = Double(cg.height)
    let t0 = Date()
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.recognitionLanguages = ["ru-RU", "en-US"]
    req.usesLanguageCorrection = true
    try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
    var lines: [[String: Any]] = []
    for obs in req.results ?? [] {
        guard let top = obs.topCandidates(1).first else { continue }
        let b = obs.boundingBox  // нормированные, начало внизу слева
        lines.append([
            "text": top.string, "conf": Double(top.confidence),
            "x": Int(b.minX * W), "y": Int((1 - b.maxY) * H),
            "w": Int(b.width * W), "h": Int(b.height * H),
        ])
    }
    let out: [String: Any] = ["file": path, "w": Int(W), "h": Int(H),
                              "ms": Int(Date().timeIntervalSince(t0) * 1000), "lines": lines]
    let data = try! JSONSerialization.data(withJSONObject: out, options: [])
    print(String(data: data, encoding: .utf8)!)
}
