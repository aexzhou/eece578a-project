//===- IndirectPrefetch.cpp - single-level indirect prefetching -----------===//
//
// EECE 578 project, State-C fallback for the Ainsworth & Jones (CGO'17) port.
//
// For every loop L and every load in L's own blocks (not in a subloop) of the form
//
//     x = A[f(B[i])]        B[i]'s address is an affine AddRec {&B[s],+,step}<L>
//                           (or &A[f(B[i])] fed into an inner loop's header
//                           phi and dereferenced there, as in HJ-2's probe)
//                           f is side-effect-free arithmetic/casts/GEPs whose
//                           other operands are loop-invariant
//
// insert, before the target load (A&J's stagger for a chain of t=2 loads):
//
//     prefetch(&B[ min(i + c,   last) ])              stride  (offset c(t-0)/t = c)
//     b' = B[ min(i + c/2, last) ]                     real, clamped load
//     prefetch(&A[ f(b') ])                            indirect (offset c(t-1)/t = c/2)
//
// "last" is the final iteration (exact backedge-taken count from SCEV). The
// clamp is what makes the cloned look-ahead load legal: it only ever reads an
// element of B that the loop itself reads on some iteration at or after the
// current one. To guarantee that, the index load must execute on every
// iteration, so L must have a single exiting block equal to its latch and the
// index load's block must dominate the latch. Prefetches never fault, and the
// value of b' feeds nothing but the prefetch, so a stale b' (if the loop writes
// B) costs performance, never correctness.
//
// Not handled (by design, see report): chains of more than one dependent load
// (HJ-8, Graph500's deeper levels), non-constant strides, loops whose trip
// count SCEV cannot compute, and outer-loop hoisting.
//
// Knobs (clang: -Xclang -load -Xclang IndirectPrefetch.so -mllvm <flag>, see README):
//   -ipf-distance=<c>   look-ahead in iterations of L (default 64, A&J's c)
//   -ipf-stride=false   indirect prefetch only (claim C3)
// Remarks: -Rpass=indirect-prefetch -Rpass-missed=indirect-prefetch
//
// Runs at the VectorizerStart extension point: after the loop simplification
// pipeline, before the vectorizer and runtime unrolling, so c counts source
// iterations, the same unit as FETCHDIST in the artifact's manual variants.
//===----------------------------------------------------------------------===//

#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/ADT/SmallVector.h"
#include "llvm/Analysis/AssumptionCache.h"
#include "llvm/Analysis/LoopInfo.h"
#include "llvm/Analysis/OptimizationRemarkEmitter.h"
#include "llvm/Analysis/ScalarEvolution.h"
#include "llvm/Analysis/ScalarEvolutionExpressions.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/Intrinsics.h"
#include "llvm/IR/PassManager.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Plugins/PassPlugin.h"
#include "llvm/Support/CommandLine.h"
#include "llvm/Transforms/Utils/LoopSimplify.h"
#include "llvm/Transforms/Utils/ScalarEvolutionExpander.h"

using namespace llvm;

#define DEBUG_TYPE "indirect-prefetch"

static cl::opt<unsigned>
    Distance("ipf-distance", cl::init(64),
             cl::desc("Look-ahead c in iterations: stride prefetch at +c, "
                      "indirect at +c/2 (A&J stagger, t=2)"));
static cl::opt<bool>
    StridePf("ipf-stride", cl::init(true),
             cl::desc("Also prefetch the index array (false = indirect only)"));

namespace {

struct Candidate {
  Value *Addr = nullptr;                     // &A[f(B[i])]: address to prefetch
  Instruction *InsertPt = nullptr;           // insert the look-ahead code here
  Instruction *At = nullptr;                 // remarks and debug location
  LoadInst *Index = nullptr;                 // B[i]
  const SCEVAddRecExpr *IndexAddr = nullptr; // {&B[s],+,step}<L>
  SmallVector<Instruction *, 8> Chain;       // Index (excl.) .. Target ptr, defs first
};

// Post-order walk from V back towards the index load. Fills C.Chain with the | Backward DDG DFS
// pure instructions to clone (operands before users). Returns false if the
// address depends on anything we cannot or may not clone.
bool walk(Value *V, Loop *L, LoopInfo &LInfo, ScalarEvolution &SE,
          Candidate &C, SmallPtrSetImpl<Instruction *> &Seen,
          std::string &Why) {
  auto *I = dyn_cast<Instruction>(V);
  if (!I || !L->contains(I))
    return true; // constant, argument, global, or defined outside L
  if (!Seen.insert(I).second)
    return true;
  if (LInfo.getLoopFor(I->getParent()) != L) {
    Why = "address depends on a value computed in an inner loop";
    return false;
  }
  if (auto *LI = dyn_cast<LoadInst>(I)) {
    // A load from a loop-invariant address (e.g. ht->buckets that LICM could
    // not hoist because of aliasing stores) is used as is: its value from the
    // current iteration is a fine guess for the look-ahead iteration, and
    // reusing it adds no memory access at all.
    if (LI != C.Index && SE.isLoopInvariant(SE.getSCEV(LI->getPointerOperand()), L))
      return true;
    if (C.Index && C.Index != LI) { // Stop at 1 dependent load. Covers IS, CG, RandomAccess, HJ-2, first level of HJ-8/Graph500
      Why = "address depends on more than one load (multi-level chain)";
      return false;
    }
    if (!LI->isSimple()) {
      Why = "index load is volatile or atomic";
      return false;
    }
    auto *AR = dyn_cast<SCEVAddRecExpr>(SE.getSCEV(LI->getPointerOperand()));
    if (!AR || AR->getLoop() != L || !AR->isAffine() ||
        !isa<SCEVConstant>(AR->getStepRecurrence(SE))) {
      Why = "index load's address is not an affine, constant-stride "
            "recurrence of this loop";
      return false;
    }
    C.Index = LI;
    C.IndexAddr = AR;
    return true;
  }
  if (isa<PHINode>(I) || I->mayReadOrWriteMemory() || I->mayHaveSideEffects() ||
      I->isTerminator()) {
    Why = "address depends on a phi, call or memory operation"; // Ainsworth & Jones, Alg. 1 lines 35-40, S4.1
    return false;
  }
  for (Value *Op : I->operands())
    if (!walk(Op, L, LInfo, SE, C, Seen, Why))
      return false;
  C.Chain.push_back(I);
  return true;
}

struct IndirectPrefetchPass : PassInfoMixin<IndirectPrefetchPass> {
  PreservedAnalyses run(Function &F, FunctionAnalysisManager &FAM) {
    auto &LI = FAM.getResult<LoopAnalysis>(F);
    auto &SE = FAM.getResult<ScalarEvolutionAnalysis>(F);
    auto &DT = FAM.getResult<DominatorTreeAnalysis>(F);
    auto &ORE = FAM.getResult<OptimizationRemarkEmitterAnalysis>(F);
    auto &AC = FAM.getResult<AssumptionAnalysis>(F);
    bool Changed = false;
    for (Loop *L : LI.getLoopsInPreorder())
      {
        // At VectorizerStart a loop guarded by "if (n > 0)" often has no
        // dedicated preheader; LoopSimplify adds one (updates DT, LI, SE).
        if (!L->isLoopSimplifyForm())
          Changed |= simplifyLoop(L, &DT, &LI, &SE, &AC, nullptr,
                                  /*PreserveLCSSA=*/false);
        Changed |= runOnLoop(L, LI, SE, DT, ORE, F.getParent()->getDataLayout());
      }
    return Changed ? PreservedAnalyses::none() : PreservedAnalyses::all();
  }

  bool runOnLoop(Loop *L, LoopInfo &LInfo, ScalarEvolution &SE, DominatorTree &DT,
                 OptimizationRemarkEmitter &ORE, const DataLayout &DL) {
    // Gather candidates first; we must not see our own clones.
    SmallVector<Candidate, 4> Cands;
    // Only L's own blocks: loads in a subloop belong to that subloop's
    // iteration space and are handled when the subloop is visited.
    SmallPtrSet<Value *, 8> AddrSeen;
    auto Consider = [&](Value *Addr, Instruction *InsertPt, Instruction *At) {
      if (!AddrSeen.insert(Addr).second)
        return;
      Candidate C;
      C.Addr = Addr;
      C.InsertPt = InsertPt;
      C.At = At;
      SmallPtrSet<Instruction *, 16> Seen;
      std::string Why;
      bool Ok = walk(Addr, L, LInfo, SE, C, Seen, Why);
      if (!C.Index)
        return; // plain affine or invariant address: not indirect, stay quiet
      if (!Ok) {
        missed(ORE, At, Why);
        return;
      }
      Cands.push_back(std::move(C));
    };
    // (a) Loads in L's own blocks: x = A[f(B[i])].
    for (BasicBlock *BB : L->blocks()) {
      if (LInfo.getLoopFor(BB) != L)
        continue;
      for (Instruction &I : *BB)
        if (auto *Ld = dyn_cast<LoadInst>(&I); Ld && Ld->isSimple())
          Consider(Ld->getPointerOperand(), Ld, Ld);
    }
    // (b) A pointer computed in L's own blocks that enters a subloop through
    // its header phi and is dereferenced there. HJ-2's probe:
    //   b = &buckets[hash(key[i])]; do { ... b->count ...; b = b->next; } while (b);
    // The prefetch goes at the end of the block that feeds the phi.
    for (Loop *Sub : L->getSubLoops())
      for (PHINode &Phi : Sub->getHeader()->phis()) {
        if (!Phi.getType()->isPointerTy() || !isDereferenced(&Phi))
          continue;
        for (unsigned K = 0; K < Phi.getNumIncomingValues(); ++K) {
          BasicBlock *In = Phi.getIncomingBlock(K);
          auto *V = dyn_cast<Instruction>(Phi.getIncomingValue(K));
          if (Sub->contains(In) || !V || LInfo.getLoopFor(In) != L)
            continue;
          Consider(V, In->getTerminator(), V);
        }
      }
    if (Cands.empty())
      return false;

    // Loop-level legality for the clamped look-ahead load. Loop bound clamping when array allocation sizes aren't known. (S4.2)
    BasicBlock *Latch = L->getLoopLatch();
    const SCEV *BTC = SE.getBackedgeTakenCount(L);
    std::string LoopWhy;
    if (!L->getLoopPreheader())
      LoopWhy = "loop has no preheader";
    else if (!Latch || L->getExitingBlock() != Latch) // no early exits in L
      LoopWhy = "loop does not exit only from its latch";
    else if (isa<SCEVCouldNotCompute>(BTC))
      LoopWhy = "trip count is not computable, so the look-ahead load cannot be clamped";
    if (!LoopWhy.empty()) {
      for (auto &C : Cands)
        missed(ORE, C.At, LoopWhy);
      return false;
    }

    LLVMContext &Ctx = L->getHeader()->getContext();
    Type *I64 = Type::getInt64Ty(Ctx);
    const SCEV *Last = SE.getNoopOrZeroExtend(BTC, I64);
    SCEVExpander Exp(SE, "ipf");
    unsigned D = std::max(1u, (unsigned)Distance); // offsets = c(t-l)/l, with default c=64
    unsigned DInd = std::max(1u, D / 2);

    // &B[s + min(iter + K, last) * step]
    auto AheadAddr = [&](const SCEVAddRecExpr *AR, unsigned K) {
      const SCEV *Iter = SE.getAddRecExpr(SE.getConstant(I64, K),
                                          SE.getConstant(I64, 1), L,
                                          SCEV::FlagAnyWrap);
      const SCEV *Clamped = SE.getUMinExpr(Iter, Last);
      const SCEV *Step =
          SE.getNoopOrSignExtend(AR->getStepRecurrence(SE), I64);
      return SE.getAddExpr(AR->getStart(), SE.getMulExpr(Clamped, Step));
    };

    auto Prefetch = [&](IRBuilder<> &B, Value *Ptr) {
      B.CreateIntrinsic(Intrinsic::prefetch, {Ptr->getType()},
                        {Ptr, B.getInt32(0) /*read*/, B.getInt32(3) /*locality*/,
                         B.getInt32(1) /*data*/});
    };

    SmallPtrSet<LoadInst *, 4> StrideDone;
    for (Candidate &C : Cands) {
      if (!DT.dominates(C.Index->getParent(), Latch)) {
        missed(ORE, C.At, "index load does not execute on every iteration");
        continue;
      }
      Type *PtrTy = C.Index->getPointerOperandType();

      // 1. Stride prefetch of B, once per index load, placed before it.
      if (StridePf && StrideDone.insert(C.Index).second) {
        IRBuilder<> B(C.Index);
        B.SetCurrentDebugLocation(C.Index->getDebugLoc());
        Value *P = Exp.expandCodeFor(AheadAddr(C.IndexAddr, D), PtrTy,
                                     C.Index->getIterator());
        Prefetch(B, P);
      }

      // 2. Clamped look-ahead load of B, then the cloned address chain.
      IRBuilder<> B(C.InsertPt);
      B.SetCurrentDebugLocation(C.At->getDebugLoc());
      Value *P = Exp.expandCodeFor(AheadAddr(C.IndexAddr, DInd), PtrTy,
                                   C.InsertPt->getIterator());
      uint64_t StepBytes = cast<SCEVConstant>(C.IndexAddr->getStepRecurrence(SE))
                               ->getAPInt().abs().getZExtValue();
      LoadInst *NewIdx = B.CreateAlignedLoad(
          C.Index->getType(), P,
          StepBytes ? commonAlignment(C.Index->getAlign(), StepBytes)
                    : C.Index->getAlign(),
          "ipf.idx");

      DenseMap<Value *, Value *> VMap;
      VMap[C.Index] = NewIdx;
      for (Instruction *I : C.Chain) { // Cloning address chain & replacing final load with prefetch (Alg. 1 lines 45-54, S4.3, Fig 3)
        Instruction *Cl = I->clone();
        for (Use &U : Cl->operands())
          if (auto It = VMap.find(U.get()); It != VMap.end())
            U.set(It->second);
        B.Insert(Cl, I->getName() + ".ipf");
        VMap[I] = Cl;
      }
      Value *AheadPtr = VMap.lookup(C.Addr);
      Prefetch(B, AheadPtr);

      ORE.emit([&] {
        return OptimizationRemark(DEBUG_TYPE, "IndirectPrefetch", C.At)
               << "prefetching indirect load: c=" << ore::NV("Distance", D)
               << ", indirect at +" << ore::NV("IndirectOffset", DInd)
               << (StridePf ? ", stride at +" : ", stride off")
               << (StridePf ? ore::NV("StrideOffset", D) : ore::NV("StrideOffset", 0u))
               << ", cloned " << ore::NV("ChainLength", (unsigned)C.Chain.size())
               << " instruction(s)";
      });
    }
    return true;
  }

  // P (or a constant-offset GEP of it) is used as a load address.
  static bool isDereferenced(Value *P) {
    for (User *U : P->users()) {
      if (auto *Ld = dyn_cast<LoadInst>(U); Ld && Ld->getPointerOperand() == P)
        return true;
      if (auto *G = dyn_cast<GetElementPtrInst>(U);
          G && G->getPointerOperand() == P && G->hasAllConstantIndices())
        for (User *GU : G->users())
          if (auto *Ld = dyn_cast<LoadInst>(GU); Ld && Ld->getPointerOperand() == G)
            return true;
    }
    return false;
  }

  static void missed(OptimizationRemarkEmitter &ORE, Instruction *I,
                     StringRef Why) {
    ORE.emit([&] {
      return OptimizationRemarkMissed(DEBUG_TYPE, "NotPrefetched", I)
             << "indirect load not prefetched: " << Why;
    });
  }

  static bool isRequired() { return false; }
};

} // namespace

extern "C" LLVM_ATTRIBUTE_WEAK PassPluginLibraryInfo llvmGetPassPluginInfo() {
  return {LLVM_PLUGIN_API_VERSION, "IndirectPrefetch", LLVM_VERSION_STRING,
          [](PassBuilder &PB) {
            // clang -O1+ with -fpass-plugin
            PB.registerVectorizerStartEPCallback(
                [](FunctionPassManager &FPM, OptimizationLevel) {
                  FPM.addPass(IndirectPrefetchPass());
                });
            // opt -passes=indirect-prefetch
            PB.registerPipelineParsingCallback(
                [](StringRef Name, FunctionPassManager &FPM,
                   ArrayRef<PassBuilder::PipelineElement>) {
                  if (Name != "indirect-prefetch")
                    return false;
                  FPM.addPass(IndirectPrefetchPass());
                  return true;
                });
          }};
}
