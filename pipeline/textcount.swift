// Counts printed text in pictures with the text recognition built into macOS. Runs on this Mac; no text is ever printed or stored.
// Input: lines of "id<TAB>path". Output: id, text lines, characters, share of the picture covered by text, longest run of digits,
// confidence and area share of the best sheet of paper found.
import Foundation
import Vision

while let line = readLine() {
    let p = line.components(separatedBy: "\t")
    guard p.count == 2 else { continue }
    autoreleasepool {
        let text = VNRecognizeTextRequest()
        text.recognitionLevel = .accurate
        text.recognitionLanguages = ["zh-Hans", "en-US"]
        text.usesLanguageCorrection = false
        let paper = VNDetectDocumentSegmentationRequest()
        do { try VNImageRequestHandler(url: URL(fileURLWithPath: p[1])).perform([text, paper]) }
        catch { print("\(p[0])\terror \((error as NSError).domain) \((error as NSError).code)"); fflush(stdout); return }
        var lines = 0, chars = 0, digits = 0
        var area = 0.0
        for o in text.results ?? [] {
            guard let s = o.topCandidates(1).first, s.confidence >= 0.3 else { continue }
            lines += 1
            chars += s.string.filter { $0.isLetter || $0.isNumber }.count
            area += Double(o.boundingBox.width * o.boundingBox.height)
            var run = 0
            for c in s.string where c != " " && c != "-" { run = c.isASCII && c.isNumber ? run + 1 : 0; digits = max(digits, run) }
        }
        let best = (paper.results ?? []).max { $0.confidence < $1.confidence }
        let size = best.map { Double($0.boundingBox.width * $0.boundingBox.height) } ?? 0
        print("\(p[0])\t\(lines)\t\(chars)\t\(area)\t\(digits)\t\(best?.confidence ?? 0)\t\(size)")
        fflush(stdout)
    }
}
