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

#include <rocketride/node_api.h>

#include "objstore.hpp"
#include "s3.hpp"

extern "C" ROCKETRIDE_NODE_API bool initializeNode() noexcept {
    using namespace rocketride::store::filter;

    objstore::base::init();

    if (auto ccode = rocketride::Factory::registerFactory(
            objstore::IFilterInstance::Factory, s3::IFilterInstance::Factory, objstore::IFilterGlobal::Factory,
            s3::IFilterGlobal::Factory, objstore::IFilterEndpoint::Factory, s3::IFilterEndpoint::Factory)) {
        LOG(Services, "Failed to register the objstore factories:", ccode);
        objstore::base::deinit();
        return false;
    }

    return true;
}

extern "C" ROCKETRIDE_NODE_API void deinitializeNode() noexcept {
    using namespace rocketride::store::filter;

    rocketride::Factory::deregisterFactory(objstore::IFilterInstance::Factory, s3::IFilterInstance::Factory,
                                           objstore::IFilterGlobal::Factory, s3::IFilterGlobal::Factory,
                                           objstore::IFilterEndpoint::Factory, s3::IFilterEndpoint::Factory);

    objstore::base::deinit();
}
