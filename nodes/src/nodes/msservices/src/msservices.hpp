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
//	Umbrella header for the msServices node, mirroring the include order
//	store.hpp used while these endpoints lived in infra
//
//-----------------------------------------------------------------------------
#pragma once

#include <infra.h>

// cpprest comes in through the infra PCH, which has to include it before
// anything instantiates std::char_traits<unsigned char>

#include "outlook/constants.hpp"
#include "ms_connector/ms_connector.hpp"
#include "ms_connector/ms_sharepoint_connector/ms_sharepoint_connector.hpp"
#include "ms_connector/ms_email_connector/ms_email_connector.hpp"
#include "ms_connector/ms_email_connector/ms_email_container.hpp"
#include "sharepoint/base.hpp"
#include "outlook/base.hpp"
