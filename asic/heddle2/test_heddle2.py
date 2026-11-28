"""Reference-machine checks that need no simulator and no training library."""
import json
import random
import trace
import unittest
from math import sqrt

import compile as packer
import vm


def tiny(program_builder, a_words=16, context=8):
    """An image holding a hand-written program, for testing single instructions."""
    out = packer.Builder(packer.LANES)
    program_builder(out)
    out.emit(vm.END)
    return vm.Image(packer.LANES, out.program, out.weights, a_words, 8, context)


class Heddle2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = packer.load()
        cls.image, cls.addr = packer.build(cls.model)

    def logits(self, machine):
        at = self.addr["logit"] * self.image.lanes
        return machine.act[at:at + self.image.vocab]

    def test_image_survives_packing(self):
        copy = vm.Image.unpack(self.image.pack())
        self.assertEqual((copy.program, copy.weights, copy.a_words, copy.vocab, copy.context, copy.seed),
                         (self.image.program, self.image.weights, self.image.a_words, self.image.vocab,
                          self.image.context, self.image.seed))
        with self.assertRaises(ValueError):
            vm.Image.unpack(self.image.pack()[:-1])

    def test_stale_memory_never_changes_a_result(self):
        clean, noisy = vm.Machine(self.image), vm.Machine(self.image, noise=True)
        rng = random.Random(3)
        for number in range(self.image.context + 12):
            if clean.full:
                clean.clear()
                noisy.clear()
            token, sample = rng.randrange(self.image.vocab), number % 3 == 0
            self.assertEqual(clean.step(token, sample), noisy.step(token, sample))
            self.assertEqual(self.logits(clean), self.logits(noisy))

    def test_context_limit_and_clear(self):
        machine, fresh = vm.Machine(self.image), vm.Machine(self.image)
        first = [machine.step(t % self.image.vocab, True) for t in range(self.image.context)]
        self.assertTrue(machine.full)
        with self.assertRaises(RuntimeError):
            machine.step(0)
        machine.clear()
        self.assertEqual(first, [machine.step(t % self.image.vocab, True) for t in range(self.image.context)])
        self.assertEqual(first, [fresh.step(t % self.image.vocab, True) for t in range(self.image.context)])

    def test_matvec_is_a_shifted_clamped_ternary_product(self):
        rng = random.Random(1)
        rows = [[rng.choice((-1, 0, 1)) for _ in range(16)] for _ in range(8)]
        for relu, shift in ((0, 0), (0, 3), (1, 2)):
            image = tiny(lambda out: out.emit(vm.MATVEC, 4, 0, out.trits(rows), 8, 2, flag=relu, imm=shift))
            machine = vm.Machine(image)
            machine.act[:16] = x = [rng.randint(-127, 127) for _ in range(16)]
            machine.step(0)
            expect = [vm.clamp(sum(w * v for w, v in zip(row, x)) >> shift, 0 if relu else -127) for row in rows]
            self.assertEqual(machine.act[32:40], expect)

    def test_attention_weights_are_masked_ordered_and_sum_near_128(self):
        def program(out):
            out.emit(vm.EXPW, 2, 0, n1=16)
            out.emit(vm.SUM, a=2, n1=2)
            out.emit(vm.RECIP)
            out.emit(vm.SCALE, 2, 2, n1=2)

        rng = random.Random(2)
        for position in (0, 3, 7, 15):
            machine = vm.Machine(tiny(program, context=16))
            machine.act[:16] = scores = [rng.randint(-60, 60) for _ in range(16)]
            machine.pos = position
            machine.step(0)
            weights = machine.act[16:32]
            self.assertTrue(all(w == 0 for w in weights[position + 1:]))
            self.assertTrue(110 <= sum(weights) <= 129, sum(weights))
            best = max(range(position + 1), key=lambda t: scores[t])
            self.assertEqual(max(weights), weights[best])

    def test_scale_factors_track_the_exact_ratios(self):
        for acc in list(range(1, 400)) + [1000, 4097, 65535, 123456, 2 ** 22 + 1]:
            mantissa, shift = vm.reciprocal(acc, 0)
            self.assertAlmostEqual(mantissa / 2 ** shift * acc / 128, 1.0, delta=0.012)
        for acc in list(range(64, 600)) + [5000, 70000, 64 * 127 * 127]:
            mantissa, shift = vm.reciprocal_root(acc, 0)
            self.assertAlmostEqual(mantissa / 2 ** shift * sqrt(acc) / 128, 1.0, delta=0.02)
        self.assertEqual(vm.reciprocal(0, 0), (0, 0))
        self.assertEqual(vm.reciprocal_root(0, 3), (0, 0))

    def test_a_model_of_another_shape_runs_on_the_same_machine(self):
        other = trace.random_model(4, vocab=24, context=16, width=32, heads=4, hidden=40, layers=3)
        image, _ = packer.build(other)
        machine = vm.Machine(image, noise=True)
        results = [machine.step(t % 24, t % 2 == 0) for t in range(16)]
        self.assertTrue(machine.full and all(0 <= r < 24 for r in results))
        # 3 to embed, 16 plus 6 per head for each layer, 6 to finish
        self.assertEqual(len(image.program) // 8, 3 + 3 * (16 + 6 * 4) + 6)

    def test_training_facts_are_recorded(self):
        facts = json.loads(packer.MODEL.read_text())["training"]
        self.assertLess(facts["held_out_bits_per_char"], 4.0)
        self.assertEqual(len(facts["corpus_rev"]), 40)
        self.assertEqual(packer.counts(self.model)[0], 67584)


if __name__ == "__main__":
    unittest.main()
