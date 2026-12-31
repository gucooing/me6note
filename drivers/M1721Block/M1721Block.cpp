// Read-only transport for the two D20AP media on m1721. IOStorageFamily owns
// partition discovery, media publication and BSD client attachment.
#include <IOKit/IOLib.h>
#include <IOKit/storage/IOBlockStorageDevice.h>
#include <libkern/c++/OSKext.h>

extern "C" {
#include "m1721_disk.h"
extern void (*m1721_publish_images)(void);
}

static_assert(sizeof(IOService) == 0x88 && sizeof(IOBlockStorageDevice) == 0x90,
    "unexpected D20AP storage class layout");

class M1721Block : public IOBlockStorageDevice {
	OSDeclareDefaultStructors(M1721Block)
	unsigned index;
	UInt64 capacity;

public:
	bool configure(unsigned unit, IOService *provider);
	IOReturn doEjectMedia() override { return kIOReturnUnsupported; }
	IOReturn doFormatMedia(UInt64) override { return kIOReturnNotWritable; }
	UInt32 doGetFormatCapacities(UInt64 *, UInt32) const override { return 0; }
	char *getVendorString() override { return const_cast<char *>("Meizu"); }
	char *getProductString() override { return const_cast<char *>(index ? "SystemOS" : "OS"); }
	char *getRevisionString() override { return const_cast<char *>("20H392"); }
	char *getAdditionalDeviceInfoString() override { return const_cast<char *>("SDCC1 read-only image"); }
	IOReturn reportBlockSize(UInt64 *size) override { *size = M6_SECTOR; return kIOReturnSuccess; }
	IOReturn reportEjectability(bool *flag) override { *flag = false; return kIOReturnSuccess; }
	IOReturn reportMaxValidBlock(UInt64 *last) override { *last = capacity - 1; return kIOReturnSuccess; }
	IOReturn reportMediaState(bool *present, bool *changed) override {
		*present = true;
		if (changed) *changed = false;
		return kIOReturnSuccess;
	}
	IOReturn reportRemovability(bool *flag) override { *flag = false; return kIOReturnSuccess; }
	IOReturn reportWriteProtection(bool *flag) override { *flag = true; return kIOReturnSuccess; }
	IOReturn getWriteCacheState(bool *flag) override { *flag = false; return kIOReturnSuccess; }
	IOReturn setWriteCacheState(bool) override { return kIOReturnUnsupported; }
	IOReturn doUnmap(IOBlockStorageDeviceExtent *, UInt32, IOStorageUnmapOptions) override {
		return kIOReturnNotWritable;
	}
	IOReturn doSynchronizeCache() override { return kIOReturnSuccess; }
	IOReturn doSynchronize(UInt64, UInt64, IOOptionBits) override { return kIOReturnSuccess; }
	IOReturn doAsyncReadWrite(IOMemoryDescriptor *, UInt64, UInt64, IOStorageAttributes *,
	    IOStorageCompletion *) override;
};

static void publish_images();
OSDefineMetaClassAndStructorsWithInit(M1721Block, IOBlockStorageDevice, m1721_publish_images = publish_images)

bool
M1721Block::configure(unsigned unit, IOService *provider)
{
	index = unit;
	capacity = index ? M6_SYS_SECTORS : M6_OS_SECTORS;
	if (!init(nullptr)) return false;
	setLocation(index ? "1" : "0");
	if (!attach(provider)) return false;
	if (!start(provider)) {
		detach(provider);
		return false;
	}
	registerService();
	IOLog("m1721: %s registered, %llu sectors read only\n", getProductString(), capacity);
	return true;
}

IOReturn
M1721Block::doAsyncReadWrite(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count,
    IOStorageAttributes *, IOStorageCompletion *completion)
{
	if (!buffer || !completion || !completion->action || !count ||
	    block >= capacity || count > capacity - block || buffer->getLength() < count * M6_SECTOR) {
		return kIOReturnBadArgument;
	}
	if (buffer->getDirection() == kIODirectionOut) return kIOReturnNotWritable;
	if (buffer->getDirection() != kIODirectionIn) return kIOReturnBadArgument;

	// The descriptor may be segmented. Keep its callbacks outside the SDCC1
	// lock and use a private, bounded buffer, even for concurrent requests.
	const UInt64 bytes = count * M6_SECTOR;
	constexpr IOByteCount chunkBytes = M6_CHUNK * M6_SECTOR;
	const IOByteCount limit = bytes < chunkBytes ? bytes : chunkBytes;
	void *bounce = IOMallocData(limit);
	if (!bounce) return kIOReturnNoMemory;
	UInt64 done = 0;
	IOReturn status = kIOReturnSuccess;
	while (done < bytes) {
		const IOByteCount n = bytes - done < limit ? bytes - done : limit;
		if (m1721_image_read(index, block * M6_SECTOR + done, bounce, (uint32_t)n)) {
			status = kIOReturnIOError;
			break;
		}
		IOByteCount copied = buffer->writeBytes(done, bounce, n);
		done += copied;
		if (copied != n) {
			status = kIOReturnUnderrun;
			break;
		}
	}
	IOFreeData(bounce, limit);
	completion->action(completion->target, completion->parameter, status, done);
	return kIOReturnSuccess;
}

static bool
media_arrived(void *, void *, IOService *media, IONotifier *)
{
	auto *uuid = OSDynamicCast(OSString, media->getProperty("UUID"));
	auto *content = OSDynamicCast(OSString, media->getProperty("Content"));
	IOLog("m1721: %s %s %s\n", media->getMetaClass()->getClassName(),
	    content ? content->getCStringNoCopy() : "-", uuid ? uuid->getCStringNoCopy() : "-");
	return true;
}

static void
publish_images()
{
	// No driver personality can match this transport until the base class
	// itself has been initialized by the real storage kext.
	OSReturn result = OSKext::loadKextWithIdentifier("com.apple.iokit.IOStorageFamily", false, true);
	auto *name = OSSymbol::withCStringNoCopy("IOBlockStorageDevice");
	const OSMetaClass *base = name ? OSMetaClass::getMetaClassWithName(name) : nullptr;
	OSSafeReleaseNULL(name);
	IOService *provider = IOService::getServiceRoot();
	if (result != kOSReturnSuccess || !provider || !base || base != &IOBlockStorageDevice::gMetaClass ||
	    base->getSuperClass() != IOService::metaClass || base->getClassSize() != sizeof(IOBlockStorageDevice) ||
	    IOService::metaClass->getClassSize() != sizeof(IOService)) {
		IOLog("m1721: IOStorageFamily load=%x, base class unavailable or incompatible\n", result);
		return;
	}
	OSDictionary *match = IOService::serviceMatching("IOMedia");
	if (match) {
		// Boot-lifetime observer. Never manufacture a disk name or volume UUID.
		IOService::addMatchingNotification(gIOFirstPublishNotification, match, media_arrived, nullptr);
		match->release();
	}
	for (unsigned unit = 0; unit < 2; ++unit) {
		M1721Block *device = OSTypeAlloc(M1721Block);
		if (!device || !device->configure(unit, provider)) {
			IOLog("m1721: IOBlockStorageDevice %u failed to start\n", unit);
		}
		OSSafeReleaseNULL(device);
	}
}
