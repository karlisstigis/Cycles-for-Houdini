// SPDX-License-Identifier: Apache-2.0
#pragma once
#include <HOM/HOM_Module.h>
#include <pybind11/pybind11.h>
#include <optional>
#include <utility>

namespace cycles_houdini::python_detail {
// Houdini work entered from Python: cooking nodes and evaluating parameters.
//
// A cook can run VEX on TBB worker threads while this thread waits for them, and a parameter that VEX reads
// with ch() can hold a Python expression: each worker then needs the Python GIL. Holding the GIL here
// deadlocks Houdini for good. Houdini's own hou functions wrap such work in HOM_AutoLock, which releases the
// GIL (and the import lock) and takes the HOM lock, so that other Python threads neither wait on this thread
// nor change nodes during the cook. Every binding uses this one scope around all of its Houdini work.
//
// Inside the scope no Python object is created, copied or destroyed. Code that calls Python from inside it
// takes PythonCall first (prepare_material_graph does); Houdini's own Python calls during a cook (Python SOPs,
// expressions, callbacks) take the GIL themselves.
class HostWork {
public:
  HostWork() = default;
  HostWork(const HostWork &) = delete;
  HostWork &operator=(const HostWork &) = delete;

private:
  HOM_AutoLock lock_;
};

// One Houdini call as an expression: `auto value = host_work([&] { return cook(...); });`
template <class F> decltype(auto) host_work(F &&work) {
  HostWork scope;
  return std::forward<F>(work)();
}

// Re-acquires the GIL inside HostWork (and is a no-op where the GIL is held already).
using PythonCall = pybind11::gil_scoped_acquire;
} // namespace cycles_houdini::python_detail
