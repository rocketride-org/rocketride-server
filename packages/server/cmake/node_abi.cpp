// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

//-----------------------------------------------------------------------------
//
//	Compiled into every C++ node module by rocketride_add_node (R394), never
//	into the engine: it lives here, outside the trees engLib and apLib glob
//	their sources from. It exports the layout stamp of the engine headers the
//	module was built against, which the loader compares with its own
//	(Factory::loadNode) before the module's initializeNode runs.
//
//-----------------------------------------------------------------------------
#include <node_api.h>

#include <engLib/eng.h>
#include <engLib/store/headers/abi.hpp>

//-------------------------------------------------------------------------
/// @details
///		The layout stamp of the headers this module was compiled with
///	@returns
///		engine::store::abiStamp() as this module sees the classes
//-------------------------------------------------------------------------
extern "C" ROCKETRIDE_NODE_API uint64_t rocketrideNodeAbi() noexcept {
    return engine::store::abiStamp();
}
